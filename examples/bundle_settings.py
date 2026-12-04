"""Bundles: many named settings in one socket, and settings carried by a geometry.

"Bar Settings" packs its inputs into a bundle (like a configure node).
"Bars" reads them back from the geometry it is given (like a solver), so the two can be
chained through a single Geometry socket. Shows Combine / Separate Bundle, Store / Get Bundle
Item (by path) and Set / Get Geometry Bundle.
"""
from gnscript import Tree

# configure: settings -> bundle, attached to the geometry
cfg = Tree("Bar Settings")
geo = cfg.input("Geometry")
settings = cfg.combine_bundle(height=cfg.input("Height", "FLOAT", default=1.5),
                              radius=cfg.input("Radius", "FLOAT", default=0.08))
# one more item by path; its type (INT) is inferred from the linked value
settings = cfg.store_bundle_item(settings, path="sides", item=cfg.input("Sides", "INT", default=6, min=3))
cfg.output("Geometry", cfg.set_geometry_bundle(geo, settings))

# consumer: geometry (with its bundle) -> bars on its points
bars = Tree("Bars")
geo = bars.input("Geometry")
bundle = bars.get_geometry_bundle(geo).bundle
s = bars.separate_bundle(bundle, height="FLOAT", radius="FLOAT")
sides = bars.get_bundle_item(bundle, "INT", path="sides").item
pts = bars.mesh_to_points(geo)
with bars.for_each_element(pts, domain="POINT", pos=bars.position()) as fe:
    bar = bars.cylinder(vertices=sides, radius=s.radius, depth=s.height).mesh
    fe.generate(bars=bars.transform_geometry(bar, translation=fe.pos + bars.combine_xyz(z=s.height / 2)))
bars.output("Geometry", fe.result.bars)

g = Tree("BundleSettings")
grid = g.grid(size_x=3, size_y=3, vertices_x=6, vertices_y=6).mesh
g.output("Geometry", g.group(bars, g.group(cfg, grid, height=g.input("Height", "FLOAT", default=1.5))))
main = g
