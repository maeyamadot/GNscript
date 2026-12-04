"""Cones scattered on a sphere, aligned to the surface, random scale.

Shows: a reusable sub-group, multi-input join, field math, separate outputs.
"""
from gnscript import Tree

# --- reusable group: one spike ------------------------------------------------
spike = Tree("Spike")
length = spike.input("Length", "FLOAT", default=0.4)
cone = spike.cone(vertices=8, radius_bottom=0.06, depth=length)
# move the cone so its base sits at the origin (cone is centered on Z)
lifted = spike.transform_geometry(cone.mesh, translation=spike.combine_xyz(z=length / 2))
spike.output("Geometry", lifted)

# --- main tree ------------------------------------------------------------------
g = Tree("SpikyBall")
density = g.input("Density", "FLOAT", default=30.0, min=0)
seed = g.input("Seed", "INT", default=0)

ball = g.ico_sphere(radius=1.0, subdivisions=4)
pts = g.distribute_points_on_faces(ball.mesh, density=density, seed=seed)

# rotate so the spike's +Z follows the surface normal
rot = g.align_rotation_to_vector(vector=pts.normal, axis="Z")
scale = g.random_value(min=0.4, max=1.6, seed=seed)

spikes = g.instance_on_points(pts.points, instance=g.group(spike, length=0.5),
                              rotation=rot, scale=scale)

g.output("Geometry", g.join_geometry([ball.mesh, g.realize_instances(spikes)]))
main = g
