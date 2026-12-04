"""Repeat zone: stack a twisted, tapering tower block by block."""
from gnscript import Tree

g = Tree("RepeatTower")
count = g.input("Count", "INT", default=14, min=1)
twist = g.input("Twist", "FLOAT", default=0.15)

block = g.cube(size=(1.0, 1.0, 0.2)).mesh

# loop state: the whole tower so far, and the most recent block
with g.repeat(count, tower=block, top=block) as loop:
    nxt = g.transform_geometry(
        loop.top,
        translation=(0.0, 0.0, 0.22),
        rotation=g.euler_to_rotation(g.combine_xyz(z=twist)),
        scale=(0.94, 0.94, 0.94),
    )
    loop.set(tower=g.join_geometry([loop.tower, nxt]), top=nxt)

g.output("Geometry", loop.result.tower)
main = g
