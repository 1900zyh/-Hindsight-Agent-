"""Explicit startup selection for the isolated DSH factory. No import startup."""
async def create_worker(runtime):
    import sys
    from pathlib import Path
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    from memory_guard.isolated_dsh_factory import create_worker as compose
    return await compose(runtime)
