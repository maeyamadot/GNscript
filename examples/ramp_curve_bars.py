"""Color Ramp, Float Curve and Index Switch: a row of bars.

height = Float Curve(x), color = Color Ramp(x), width = Index Switch(index % 3).
"""
from gnscript import Tree

g = Tree("RampCurveBars")
count = g.input("Count", "INT", default=24, min=2)
height = g.input("Height", "FLOAT", default=3.0)

pts = g.mesh_line(count=count, offset=(0.25, 0, 0)).mesh
x = g.index() / (count - 1)                                   # 0..1 along the row

shape = g.float_curve(value=x, points=[(0, 0.1), (0.4, 0.9, "VECTOR"), (0.7, 0.4), (1, 1)])
col = g.color_ramp(x, stops=[(0, (0.1, 0.2, 1)), (0.5, (1, 1, 1)), (1, (1, 0.2, 0.05))],
                   interpolation="EASE")
width = g.index_switch(g.index() % 3, 0.18, 0.12, 0.06)

bar = g.transform_geometry(g.cube(size=(1, 1, 1)).mesh, translation=(0, 0, 0.5))
inst = g.instance_on_points(pts, instance=bar,
                            scale=g.combine_xyz(x=width.output, y=width.output, z=shape.value * height))
mesh = g.realize_instances(inst)
mesh = g.store_named_attribute(mesh, "FLOAT_COLOR", "POINT", name="color", value=col.color)
g.output("Geometry", mesh)
main = g
