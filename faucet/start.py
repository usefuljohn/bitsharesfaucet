"""Puts the parts together. A live faucet refuses to start until its own check passes."""

from .chain import Node
from .service import Faucet
from .store import Store


def build(config, node=None):
    """Assemble a Faucet from config; refuse to start live if its own check fails."""
    signer = None
    if config.mode == "live":
        from .signer import Signer

        signer = Signer(config.key_file)
    faucet = Faucet(
        config,
        node or Node(config.nodes, config.chain_id),
        Store(config.database),
        signer,
    )
    if signer:
        _, problems = faucet.check()
        if problems:
            raise SystemExit("Not starting: " + "; ".join(problems))
    return faucet
