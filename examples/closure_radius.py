"""Closure zone + Evaluate Closure: pass a function around as a value."""
from gnscript import Tree

g = Tree("ClosureRadius")
k = g.input("K", "FLOAT", default=0.5)

# f(x) = x * k + 0.2   (k is captured from outside the closure)
with g.closure(inputs={"x": "FLOAT"}, outputs={"y": "FLOAT"}) as f:
    f.set(y=f.x * k + 0.2)

r = g.evaluate_closure(f.result.closure, outputs={"y": "FLOAT"}, x=2.0)
g.output("Geometry", g.ico_sphere(radius=r.y, subdivisions=3).mesh)
main = g
