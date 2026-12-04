"""Library node without geometry: remap a value (field) to 0..1, plus an eased version."""
from gnscript import Tree

g = Tree("Remap")
x = g.input("Value", "FLOAT")
lo = g.input("Min", "FLOAT", default=0.0)
hi = g.input("Max", "FLOAT", default=1.0)
t = g.clamp((x - lo) / (hi - lo))
g.output("Factor", t)
g.output("Smooth", g.float_curve(value=t, points=[(0, 0), (0.5, 0.2), (1, 1)]).value)
main = g
