def free_closed_apps():
    """FastAPI caches whether each endpoint and dependency is a coroutine or generator in three
    module-level lru_caches of 4096 entries, keyed by the callable itself. An app's closures and
    bound methods then keep the whole app (and its state) alive after its test: a full run grew
    past the 3 GB cap. One app per process in production never fills them."""
    import fastapi.dependencies.models as models

    for cached in (models._is_gen_callable_cached, models._is_async_gen_callable_cached,
                   models._is_coroutine_callable_cached):
        cached.cache_clear()
