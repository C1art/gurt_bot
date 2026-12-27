import importlib
import pkgutil

FEATURES_PACKAGE = "gurtbot.features"


def find_features() -> list[str]:
    """Return the import name of every feature package."""
    package = importlib.import_module(FEATURES_PACKAGE)
    modules = pkgutil.iter_modules(package.__path__, f"{FEATURES_PACKAGE}.")
    return [module.name for module in modules if module.ispkg]
