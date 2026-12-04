# GNScript Live, development entry: add the folder `blender` of this repository as a
# local extension repository (Preferences > Get Extensions > Repositories > + >
# Add Local Repository), then enable "GNScript Live". The add-on runs from the
# repository root, so edits apply without reinstalling (gnscript library and scripts:
# at once; the add-on UI: after a Blender restart).
#
# The root is loaded as the subpackage "<this extension>.dev": no sys.path change and
# no top-level module (extension policy).
import importlib.util
import os
import sys

_ROOT = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", ".."))
_NAME = __name__ + ".dev"


def register():
    for n in [n for n in sys.modules if n == _NAME or n.startswith(_NAME + ".")]:
        del sys.modules[n]  # fresh code from the repository on every enable
    spec = importlib.util.spec_from_file_location(_NAME, os.path.join(_ROOT, "__init__.py"),
                                                  submodule_search_locations=[_ROOT])
    mod = importlib.util.module_from_spec(spec)
    sys.modules[_NAME] = mod
    spec.loader.exec_module(mod)
    mod.register()


def unregister():
    mod = sys.modules.get(_NAME)
    if mod is not None:
        mod.unregister()
