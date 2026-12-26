import ipaddress
import random
import threading

from concurrent.futures import ThreadPoolExecutor

import radix


rand = random.Random(0x4d3d3d3)


def random_address(network):
    host_bits = 32 - network.prefixlen
    random_bits = rand.randint(0, 2**host_bits - 1)
    random_ip_int = int(network.network_address) + random_bits
    return ipaddress.IPv4Address(random_ip_int)


def random_network():
    # leave at least 4 bits of randomness for network addresses
    masklen = rand.randint(0, 28)
    network_int = rand.randint(0, 2**masklen - 1)
    return ipaddress.IPv4Network((network_int << (32 - masklen), masklen))


def chunks(seq, size):
    return (set(seq[pos:pos + size]) for pos in range(0, len(seq), size))


def test_multithreaded_radix():
    networks = [random_network() for _ in range(100)]
    address_lists = [
        [random_address(network) for _ in range(10)] for network in networks]
    # flatten
    addresses = [
        str(address) for addresses in address_lists for address in addresses]

    n_writers = 2
    n_readers = 4
    n_threads = n_writers + n_readers
    b = threading.Barrier(n_threads)

    random.shuffle(addresses)
    reader_chunks = list(chunks(addresses, len(addresses)//n_readers))

    random.shuffle(addresses)
    writer_chunks = list(chunks(addresses, len(addresses)//n_writers))

    r = radix.Radix()
    writers_done = threading.Event()

    def writer(addresses):
        b.wait()
        for address in addresses:
            r.add(address)

    def reader(id, addresses):
        b.wait()
        while not writers_done.is_set():
            for address in addresses:
                node = r.search_exact(address)
                if node and node.network == address:
                    node.data.setdefault('id', id)

    # spawn thread pools for readers and writers, joining readers
    # after writers have finished filling the table.
    # we want reads to happen concurrently with writes to encourage races
    reader_futures = []
    with ThreadPoolExecutor(max_workers=n_readers) as reader_pool:
        for i in range(n_readers):
            reader_futures.append(
                reader_pool.submit(reader, i, reader_chunks[i]))

        writer_futures = []
        with ThreadPoolExecutor(max_workers=n_writers) as writer_pool:
            for i in range(n_writers):
                writer_futures.append(
                    writer_pool.submit(writer, writer_chunks[i]))
        writers_done.set()

    for node in r:
        written_id = node.data.get('id', None)
        if written_id:
            assert node.network in reader_chunks[node.data['id']]


def test_multithreaded_iter_add_delete():
    prefixes = [f"10.0.{i}.0/24" for i in range(128)]
    valid = set(prefixes)
    r = radix.Radix()
    for p in prefixes:
        r.add(p)

    n_mutators = 2
    b = threading.Barrier(n_mutators + 1)
    mutators_done = threading.Event()

    def iterator():
        b.wait()
        iters = 0
        while iters < 250 or not mutators_done.is_set():
            iters += 1
            try:
                for node in r:
                    assert node.prefix in valid
                    assert node.prefixlen == 24
            except RuntimeWarning:
                pass

    def mutator(slice_prefixes):
        b.wait()
        for _ in range(150):
            for p in slice_prefixes:
                try:
                    r.delete(p)
                except KeyError:
                    pass
                r.add(p)

    with ThreadPoolExecutor(max_workers=1) as iter_pool:
        iter_future = iter_pool.submit(iterator)
        with ThreadPoolExecutor(max_workers=n_mutators) as mut_pool:
            mut_futures = [
                mut_pool.submit(mutator, prefixes[0::2]),
                mut_pool.submit(mutator, prefixes[1::2]),
            ]
            for fut in mut_futures:
                fut.result()
        mutators_done.set()
        iter_future.result()
