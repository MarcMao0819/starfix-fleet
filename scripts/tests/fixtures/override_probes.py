"""Override values accepted by an individual resolver and rejected by the path guard: a regular file with a trailing slash, a link whose text ends in one, and a chain of 33 links."""
import errno
import os

PLAIN = ('regular.jsonl', 'chain-end.jsonl')  # the files those overrides name; they must stay empty


def link_chain(home, hops):
    """c1 -> c2 -> ... -> c<hops> -> chain-end.jsonl inside `home`; returns the path of c1."""
    for hop in range(1, hops + 1):
        target = 'chain-end.jsonl' if hop == hops else 'c%d' % (hop + 1)
        os.symlink(os.path.join(home, target), os.path.join(home, 'c%d' % hop))
    return os.path.join(home, 'c1')


def kernel_rejected(home):
    """Creates the probes in `home` and returns (label, override) pairs with absolute overrides, or None
    when this kernel follows a chain of 33 links (the caller skips)."""
    for name in PLAIN:
        open(os.path.join(home, name), 'w').close()
    os.symlink(os.path.join(home, 'regular.jsonl') + os.sep, os.path.join(home, 'slashlink'))
    chain = link_chain(home, 33)
    try:
        os.stat(chain)
        return None
    except OSError as error:
        if error.errno != errno.ELOOP:
            raise
    return (('trailing-slash', os.path.join(home, 'regular.jsonl') + os.sep),
            ('link-to-trailing-slash', os.path.join(home, 'slashlink')),
            ('chain-33', chain))
