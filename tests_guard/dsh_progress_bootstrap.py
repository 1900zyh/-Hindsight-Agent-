"""Test-only fixed associated page registration around the actual factory."""
async def create_worker(runtime):
    import sys
    from pathlib import Path
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    from memory_guard.isolated_dsh_factory import create_worker as compose
    from memory_guard.pages import Pages
    from memory_guard import Claim
    bindings=await compose(runtime)
    Pages(bindings.storage.ledger).register('fixed-associated-page',[Claim('driver','version')])
    return bindings
