"""blender -b --factory-startup --python tools/dump_schema.py -- out.json"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from gnscript.schema_dump import dump  # noqa: E402

argv = sys.argv
dump(argv[argv.index("--") + 1] if "--" in argv else "gn_schema.json")
