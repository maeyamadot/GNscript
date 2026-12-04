"""For Each Geometry Element zone: one bar per grid point, height from noise.

Shows input items (fields evaluated per element), generation items
(geometry built per element and joined) and main items (values stored back
on the iterated points).
"""
from gnscript import Tree

g = Tree("ForEachBars")
grid = g.grid(size_x=4, size_y=4, vertices_x=12, vertices_y=12).mesh
points = g.mesh_to_points(grid)

noise = g.noise_texture(vector=g.position(), scale=0.6)
height = noise.factor * 2.0

with g.for_each_element(points, domain="POINT", height=height, pos=g.position()) as fe:
    # inside the zone fe.height / fe.pos are single values of the current point
    bar = g.cylinder(vertices=6, radius=0.1, depth=fe.height).mesh
    placed = g.transform_geometry(bar, translation=fe.pos + g.combine_xyz(z=fe.height / 2))
    fe.generate(bars=placed)
    fe.main(double_height=fe.height * 2)

# main item output is a field on the iterated points
marked = g.store_named_attribute(fe.result.geometry, name="double_height", value=fe.result.double_height)

g.output("Geometry", g.join_geometry([fe.result.bars, marked]))
main = g
