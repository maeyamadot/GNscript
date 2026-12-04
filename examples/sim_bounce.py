"""Simulation zone: points fall under gravity and bounce on z = 0.

Build with frames, e.g.:  python tools/gn.py build examples/sim_bounce.py --frames 40
"""
from gnscript import Tree

g = Tree("SimBounce")
gravity = g.input("Gravity", "FLOAT", default=-9.8)

pts = g.distribute_points_on_faces(g.grid(size_x=4, size_y=4).mesh, density=40).points
start = g.set_position(pts, offset=g.combine_xyz(z=g.random_value(min=1.0, max=4.0)))

# state: the points, plus a velocity attribute attached to them
with g.simulation(points=start, velocity=(0.0, 0.0, 0.0)) as sim:
    dt = sim.delta_time
    v = sim.velocity + g.combine_xyz(z=gravity) * dt
    moved = g.set_position(sim.points, offset=v * dt)

    x, y, z = g.separate_xyz(g.position())
    on_floor = z <= 0.0
    landed = g.set_position(moved, selection=on_floor, position=g.combine_xyz(x, y, 0.0))
    bounced_v = g.switch(on_floor, v, v * (1.0, 1.0, -0.6))
    sim.set(points=landed, velocity=bounced_v)

spheres = g.instance_on_points(sim.result.points, instance=g.ico_sphere(radius=0.06, subdivisions=2).mesh)
g.output("Geometry", g.realize_instances(spheres))
main = g
