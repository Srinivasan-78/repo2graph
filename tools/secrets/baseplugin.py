import importlib.util, sys, os
def pytest_collection_modifyitems(items):
    spec = importlib.util.spec_from_file_location("repo2graph._base", os.environ["BASE_SEC"])
    m = importlib.util.module_from_spec(spec); sys.modules[spec.name] = m; spec.loader.exec_module(m)
    for it in items:
        it.module.redact_content = lambda t, policy="redact-match", path="": (
            m.redact_content(t, policy, path) if "path" in m.redact_content.__code__.co_varnames else m.redact_content(t, policy))
        if hasattr(it.module, "_is_secret_path"):
            it.module._is_secret_path = m._is_secret_path
