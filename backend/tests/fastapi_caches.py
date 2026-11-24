import warnings

# Private to FastAPI (fastapi.dependencies.models), which is not pinned: looked up by name each time.
CACHE_NAMES = ("_is_gen_callable_cached", "_is_async_gen_callable_cached", "_is_coroutine_callable_cached")
_warned = False


def present() -> list:
    import fastapi.dependencies.models as models

    found = (getattr(models, name, None) for name in CACHE_NAMES)
    return [c for c in found if callable(getattr(c, "cache_clear", None))]


def free_closed_apps() -> int:
    """FastAPI caches whether each endpoint and dependency is a coroutine or generator in three
    module-level lru_caches of 4096 entries, keyed by the callable itself. An app's closures and
    bound methods then keep the whole app (and its state) alive after its test: a full run grew
    past the 3 GB cap. One app per process in production never fills them.

    Returns how many caches were emptied. A FastAPI without them warns once: if a full run goes
    out of memory again, that warning says why."""
    global _warned
    caches = present()
    for cached in caches:
        cached.cache_clear()
    if not caches and not _warned:
        _warned = True
        warnings.warn("none of FastAPI's callable caches were found (fastapi.dependencies.models."
                      f"{', '.join(CACHE_NAMES)}): closed test apps may stay alive and a full run may "
                      "outgrow the memory cap", stacklevel=2)
    return len(caches)
