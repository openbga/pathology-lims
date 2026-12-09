"""What keeps a block from being withdrawn. A block is withdrawn only while nothing has been made
from it. The app that makes something from blocks (slides cut from them, "Cut slides and order
stains on them") registers a check here from its AppConfig.ready():

    register_block_use(lambda block_ids: set(Slide.objects.filter(block_id__in=block_ids)
                                             .values_list("block_id", flat=True)))

A check takes block ids and returns those in use. histology.services.withdraw_block calls every
check after it has locked the case, its parts and the block, so a check reading rows that are
added under the case lock (cases.services, lock order) decides from what is committed.
"""

CHECKS = []


def register_block_use(check):
    if check not in CHECKS:
        CHECKS.append(check)


def blocks_in_use(block_ids):
    used = set()
    for check in CHECKS:
        used |= set(check(block_ids))
    return used
