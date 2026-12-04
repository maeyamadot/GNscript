"""Library node: twist geometry around Z (angle grows with height)."""
from gnscript import Tree

g = Tree("Twist")
geo = g.input("Geometry")
turns = g.input("Angle per Unit", "FLOAT", default=0.8)

p = g.position()
rotated = g.vector_rotate(p, "Z_AXIS", angle=g.separate_xyz(p).z * turns)
g.output("Geometry", g.set_position(geo, position=rotated))
main = g
