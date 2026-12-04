"""Particle simulation: emit from an object's surface (or fill a mesh), fall, collide.

Attach as a Geometry Nodes modifier and pick the particle Type:

    Emit    particles are born on the Emitter's surface (Rate per second) and die
            after Lifetime. Attach to a "simulation" object, e.g. an empty mesh.
    Volume  the Emitter's mesh is filled with particles on a grid (spacing
            2 * Radius, shaken by Jitter) at the first frame and they fall. No emission, no death.
            (Hide the Emitter yourself if only the particles should show.)

In both modes the object the modifier is on is just a holder (an empty mesh):
its own geometry is not used.

Objects, in the modifier panel:

    Emitter               Emit: particles are born on its surface; Volume: its mesh is filled
    Collision             a collider, e.g. a floor
    Collision Collection  more colliders (every mesh in the collection)

Particle state lives on the points as named attributes, so the simulation state
is just one geometry:
    velocity  (FLOAT_VECTOR)   m/s
    age       (FLOAT)          seconds since birth

Links (Volume + Connect), like Vellum's distance constraints: at the first frame each
particle is linked to its grid neighbours in 18 directions (axes + face diagonals).
Per iteration each link pulls/pushes both ends half way back to its rest length
(averaged Jacobi); the net move becomes velocity (position based dynamics).
Stiffness grows with Substeps * Iterations; Link Stiffness softens it; a link
stretched more than Break Stretch is cut for good. Links are only made in Volume
mode (Emit adds and removes particles, which would renumber them).

Viscosity: per step each velocity is blended toward the weighted average of up to 6
neighbours' velocities (found with Sample Nearest around the particle).

Display: the "color" point attribute shows Speed, Age (against Lifetime), Direction,
or Plain; read it with an Attribute node ("color") in the Material. Show Velocity
adds a line per particle along its velocity (length = speed * Velocity Scale).

Collision, per step, in two stages:
  1. a ray along the step (step + radius long): fast particles can't tunnel through;
     on a hit the particle is put one radius off the surface
  2. nearest surface point (Geometry Proximity) from the new position: closer than
     the radius -> pushed out along the normal to exactly one radius. This catches
     grazing hits, sliding and resting contact, for any collider shape.
When moving into the surface the velocity is split along the normal:
    normal part      reversed and scaled by Bounce
    tangential part  Coulomb friction: slowed by Friction * (normal speed change);
                     slow sliding stops (static friction). On a slope of angle a,
                     particles stick when Friction > tan(a) (30 deg: 0.58)

Particle vs particle (Particle Collisions on), relaxation repeated Iterations times
per step: the nearest other particle closer than 2 * Radius -> each moves half the
overlap apart; if they approach, the relative normal velocity is cancelled
(Particle Bounce = restitution), half by each, and their relative sliding is
slowed the same Coulomb way by Particle Friction. Colliders are re-applied after each
pass so particles are never pushed into the floor.
"""
from gnscript import Tree

# Node groups (all named "PS ..."), from the top down:
#
#   ParticleSim                      the modifier: inputs, objects, Type, simulation zone
#   ├─ PS Volume Fill                Volume: grid of particles inside the Emitter (+ links)
#   │   ├─ PS Build Links            partner index per direction (link_k)
#   │   │   └─ PS Find Link          x 18
#   │   └─ PS Rest Lengths           rest length per link (rest_k)
#   │       └─ PS Rest Length        x 18
#   ├─ PS Emit                       Emit: new particles on the Emitter's surface
#   ├─ PS Substep                    one substep: integrate, then Iterations relaxation passes
#   │   ├─ PS Move & Collide         move without crossing colliders
#   │   │   ├─ PS Ray Step           1. ray along the move
#   │   │   │   └─ PS Respond        bounce / friction velocity response
#   │   │   │       └─ PS Coulomb    friction (also used by PS Contact)
#   │   │   └─ PS Push Out           2. keep one radius off the nearest surface
#   │   │       └─ PS Respond
#   │   ├─ PS Apply                  write position / velocity / link move
#   │   └─ PS Relax Pass             one relaxation pass
#   │       ├─ PS Link Solve         distance constraints (+ breaking)
#   │       │   └─ PS Link           x 18: one direction
#   │       ├─ PS Contact            particle vs particle
#   │       ├─ PS Move & Collide
#   │       └─ PS Apply
#   ├─ PS Viscosity                  blend velocities toward the neighbours'
#   │   └─ PS Neighbour Velocity     x 6
#   └─ PS Display                    color attribute, velocity lines, link lines, material
#       ├─ PS Heat                   0..1 -> blue..red
#       ├─ PS Velocity Lines
#       └─ PS Link Lines
#           └─ PS Link Line          x 9

VELOCITY, AGE = "velocity", "age"
LINK, REST = "link_{}", "rest_{}"
LINK_DP = "link_dp"   # position change made by the links in a substep -> velocity
COLOR = "color"
LINK_OMEGA = 1.5      # over-relaxation of the averaged Jacobi link solver; larger diverges
# 18 link directions on the grid: 6 axes + 12 face diagonals
DIRS = [d for d in ((x, y, z) for x in (-1, 0, 1) for y in (-1, 0, 1) for z in (-1, 0, 1))
        if 1 <= sum(map(abs, d)) <= 2]
AXES = [d for d in DIRS if sum(map(abs, d)) == 1]
ZERO = (0.0, 0.0, 0.0)


def read(t, name, data_type):
    return t.named_attribute(name=name, data_type=data_type).attribute


def is_not_self(t, j):
    return t.compare(j, t.index(), operation="NOT_EQUAL", data_type="INT")


# =====================================================================================
# collisions with objects
# =====================================================================================
coulomb = Tree("PS Coulomb")
cf_vt = coulomb.input("Tangent Velocity", "VECTOR")
cf_j = coulomb.input("Normal Impulse", "FLOAT", description="Change of the normal velocity (>= 0)")
cf_mu = coulomb.input("Friction", "FLOAT", default=0.5, description="Coulomb coefficient")
t = coulomb
# Coulomb friction: the tangential speed drops by at most Friction * normal impulse;
# slower sliding stops completely (static friction)
vt_len = t.vector_math("LENGTH", cf_vt)
keep = t.math("MAXIMUM", 1.0 - cf_mu * cf_j / t.math("MAXIMUM", vt_len, 1e-9), 0.0)
coulomb.output("Tangent Velocity", cf_vt * keep)

respond = Tree("PS Respond")
r_vel = respond.input("Velocity", "VECTOR")
r_normal = respond.input("Normal", "VECTOR", description="Unit normal, pointing away from what was hit")
r_rest = respond.input("Restitution", "FLOAT", default=0.4)
r_mu = respond.input("Friction", "FLOAT", default=0.5)
t = respond
vn = t.vector_math("DOT_PRODUCT", r_vel, r_normal)   # < 0: moving into it
v_normal = r_normal * vn
v_tangent = t.group(coulomb, tangent_velocity=r_vel - v_normal,
                    normal_impulse=t.math("ABSOLUTE", vn) * (1.0 + r_rest), friction=r_mu).tangent_velocity
respond.output("Moving Into", vn < 0.0)
respond.output("Velocity", v_tangent - v_normal * r_rest)


def collider_inputs(t):
    return (t.input("Colliders", "GEOMETRY"), t.input("Radius", "FLOAT", default=0.03),
            t.input("Bounce", "FLOAT", default=0.4), t.input("Friction", "FLOAT", default=0.5))


ray_step = Tree("PS Ray Step")
rs_col, rs_r, rs_b, rs_f = collider_inputs(ray_step)
rs_p = ray_step.input("Position", "VECTOR")
rs_d = ray_step.input("Delta", "VECTOR")
rs_v = ray_step.input("Velocity", "VECTOR")
ray = ray_step.raycast(target_geometry=rs_col, source_position=rs_p,
                       ray_direction=ray_step.vector_math("NORMALIZE", rs_d),
                       ray_length=ray_step.vector_math("LENGTH", rs_d) + rs_r)
resp = ray_step.group(respond, velocity=rs_v, normal=ray.hit_normal, restitution=rs_b, friction=rs_f)
# "into" is judged on the motion (delta), not on the velocity: a push may oppose it
hit = ray.is_hit & (ray_step.vector_math("DOT_PRODUCT", rs_d, ray.hit_normal) < 0.0)
ray_step.output("Position", ray_step.switch(hit, rs_p + rs_d, ray.hit_position + ray.hit_normal * rs_r))
ray_step.output("Velocity", ray_step.switch(hit & resp.moving_into, rs_v, resp.velocity))

push_out = Tree("PS Push Out")
po_col, po_r, po_b, po_f = collider_inputs(push_out)
po_p = push_out.input("Position", "VECTOR")
po_v = push_out.input("Velocity", "VECTOR")
near = push_out.geometry_proximity(po_col, sample_position=po_p, target_element="FACES")
out_dir = push_out.vector_math("NORMALIZE", po_p - near.position)
touching = near.is_valid & (near.distance < po_r) & (near.distance > 1e-6)
resp = push_out.group(respond, velocity=po_v, normal=out_dir, restitution=po_b, friction=po_f)
push_out.output("Position", push_out.switch(touching, po_p, near.position + out_dir * po_r))
push_out.output("Velocity", push_out.switch(touching & resp.moving_into, po_v, resp.velocity))

move = Tree("PS Move & Collide")
mv_col, mv_r, mv_b, mv_f = collider_inputs(move)
mv_p = move.input("Position", "VECTOR")
mv_d = move.input("Delta", "VECTOR")
mv_v = move.input("Velocity", "VECTOR")
cols = dict(colliders=mv_col, radius=mv_r, bounce=mv_b, friction=mv_f)
step1 = move.group(ray_step, position=mv_p, delta=mv_d, velocity=mv_v, **cols)
step2 = move.group(push_out, position=step1.position, velocity=step1.velocity, **cols)
move.output("Position", step2.position)
move.output("Velocity", step2.velocity)

# =====================================================================================
# writing the state
# =====================================================================================
apply = Tree("PS Apply")
ap_geo = apply.input("Geometry", "GEOMETRY")
ap_p = apply.input("Position", "VECTOR")
ap_v = apply.input("Velocity", "VECTOR")
ap_dp = apply.input("Link Move", "VECTOR", description="Stored as link_dp")
# capture first (from the *current* state), so moving the points can't change the fields
cap = apply.capture_attribute(ap_geo, domain="POINT", position=ap_p, velocity=ap_v, link_move=ap_dp)
out = apply.set_position(cap.geometry, position=cap.position)
out = apply.store_named_attribute(out, name=VELOCITY, value=cap.velocity)
apply.output("Geometry", apply.store_named_attribute(out, "FLOAT_VECTOR", name=LINK_DP, value=cap.link_move))

# =====================================================================================
# links (distance constraints)
# =====================================================================================
find_link = Tree("PS Find Link")
fk_geo = find_link.input("Geometry", "GEOMETRY")
fk_off = find_link.input("Offset", "VECTOR", description="Where the grid neighbour should be, from the point")
fk_name = find_link.input("Name", "STRING", description="Attribute to store the partner index in (-1: none)")
fk_tol = find_link.input("Tolerance", "FLOAT", default=0.018, description="Max distance from the expected place")
t = find_link
target = t.position() + fk_off
j = t.sample_nearest(fk_geo, sample_position=target).index
found = t.vector_math("LENGTH", t.sample_index(fk_geo, value=t.position(), index=j) - target) < fk_tol
find_link.output("Geometry", t.store_named_attribute(fk_geo, "INT", name=fk_name,
                                                     value=t.switch(found & is_not_self(t, j), -1, j)))

build_links = Tree("PS Build Links")
bl_geo = build_links.input("Geometry", "GEOMETRY")
bl_s = build_links.input("Spacing", "FLOAT", default=0.06)
geo = bl_geo
for k, d in enumerate(DIRS):  # one Find Link per direction
    geo = build_links.group(find_link, geometry=geo, offset=build_links.combine_xyz(*(bl_s * c for c in d)),
                            name=LINK.format(k), tolerance=bl_s * 0.3).geometry
build_links.output("Geometry", geo)

rest_length = Tree("PS Rest Length")
rk_geo = rest_length.input("Geometry", "GEOMETRY")
rk_link = rest_length.input("Link", "STRING")
rk_rest = rest_length.input("Rest", "STRING")
rk_min = rest_length.input("Minimum", "FLOAT", default=0.06, description="Never below the contact distance 2r")
t = rest_length
other = t.sample_index(rk_geo, value=t.position(), index=t.named_attribute(name=rk_link, data_type="INT").attribute)
rest_length.output("Geometry", t.store_named_attribute(
    rk_geo, name=rk_rest, value=t.math("MAXIMUM", t.vector_math("LENGTH", other - t.position()), rk_min)))

rest_lengths = Tree("PS Rest Lengths")
rl_geo = rest_lengths.input("Geometry", "GEOMETRY")
rl_min = rest_lengths.input("Minimum", "FLOAT", default=0.06)
geo = rl_geo
for k in range(len(DIRS)):
    geo = rest_lengths.group(rest_length, geometry=geo, link=LINK.format(k), rest=REST.format(k), minimum=rl_min).geometry
rest_lengths.output("Geometry", geo)

one_link = Tree("PS Link")
ol_geo = one_link.input("Geometry", "GEOMETRY")
ol_link = one_link.input("Link", "STRING")
ol_rest = one_link.input("Rest", "STRING")
ol_on = one_link.input("Enabled", "BOOLEAN", default=True)
ol_break = one_link.input("Break Stretch", "FLOAT", default=0.0)
t = one_link
j = t.named_attribute(name=ol_link, data_type="INT").attribute
rest = t.named_attribute(name=ol_rest, data_type="FLOAT").attribute
d = t.sample_index(ol_geo, value=t.position(), index=j) - t.position()
length = t.vector_math("LENGTH", d)
valid = ol_on & (j >= 0)
broken = valid & (ol_break > 0.0) & ((length - rest) / rest > ol_break)
active = valid & t.boolean_math("NOT", broken)
# cut for good: the stored partner becomes -1 (the fields below then skip it, too)
one_link.output("Geometry", t.store_named_attribute(ol_geo, "INT", name=ol_link, value=t.switch(broken, j, -1)))
# each end moves half the error toward / away from the other
one_link.output("Correction", t.switch(active, ZERO, t.vector_math("NORMALIZE", d) * ((length - rest) * 0.5)))
one_link.output("Count", t.switch(active, 0.0, 1.0))

link_solve = Tree("PS Link Solve")
ls_geo = link_solve.input("Geometry", "GEOMETRY")
ls_on = link_solve.input("Enabled", "BOOLEAN", default=True)
ls_stiff = link_solve.input("Stiffness", "FLOAT", default=1.0)
ls_break = link_solve.input("Break Stretch", "FLOAT", default=0.0)
t = link_solve
geo = ls_geo
total, count = ZERO, 0.0
for k in range(len(DIRS)):  # one PS Link per direction; each stores its own cut
    lk = t.group(one_link, geometry=geo, link=LINK.format(k), rest=REST.format(k), enabled=ls_on,
                 break_stretch=ls_break)
    geo = lk.geometry
    total = total + lk.correction
    count = count + lk.count
link_solve.output("Geometry", geo)
# averaged Jacobi (sum / number of links), over-relaxed by LINK_OMEGA
link_solve.output("Correction", total * (ls_stiff * LINK_OMEGA / t.math("MAXIMUM", count, 1.0)))

# =====================================================================================
# particle vs particle
# =====================================================================================
contact = Tree("PS Contact")
ct_geo = contact.input("Geometry", "GEOMETRY")
ct_on = contact.input("Enabled", "BOOLEAN", default=True)
ct_r = contact.input("Radius", "FLOAT", default=0.03)
ct_e = contact.input("Particle Bounce", "FLOAT", default=0.2)
ct_mu = contact.input("Particle Friction", "FLOAT", default=0.5)
t = contact
p, vel = t.position(), read(t, VELOCITY, "FLOAT_VECTOR")
nearest = t.index_of_nearest(position=p)
offset = p - t.sample_index(ct_geo, value=p, index=nearest.index)
dist = t.vector_math("LENGTH", offset)
normal = t.vector_math("NORMALIZE", offset)
overlap = ct_r * 2.0 - dist
touch = ct_on & nearest.has_neighbor & (overlap > 0.0) & (dist > 1e-6)
v_rel_n = t.vector_math("DOT_PRODUCT", vel - t.sample_index(ct_geo, value=vel, index=nearest.index), normal)
v_rel = vel - t.sample_index(ct_geo, value=vel, index=nearest.index)
# each particle takes half of the impulse: dv = -(1 + e) / 2 * (v_rel . n) n
j_n = v_rel_n * (1.0 + ct_e) * -0.5
dv = normal * j_n
# friction on the relative sliding velocity, half each (Coulomb, capped by the impulse)
v_rel_t = v_rel - normal * v_rel_n
v_rel_t2 = t.group(coulomb, tangent_velocity=v_rel_t * 0.5, normal_impulse=j_n, friction=ct_mu).tangent_velocity
dv = dv + v_rel_t2 - v_rel_t * 0.5
contact.output("Push", t.switch(touch, ZERO, normal * (overlap * 0.5)))
contact.output("Velocity", t.switch(touch & (v_rel_n < 0.0), vel, vel + dv))

# =====================================================================================
# one relaxation pass, one substep
# =====================================================================================


def solver_inputs(t):
    """Inputs shared by PS Relax Pass and PS Substep, as keyword arguments for groups."""
    col, r, b, f = collider_inputs(t)
    return dict(colliders=col, radius=r, bounce=b, friction=f,
                particle_collisions=t.input("Particle Collisions", "BOOLEAN", default=True),
                particle_bounce=t.input("Particle Bounce", "FLOAT", default=0.2),
                particle_friction=t.input("Particle Friction", "FLOAT", default=0.5),
                links=t.input("Links", "BOOLEAN", default=False),
                link_stiffness=t.input("Link Stiffness", "FLOAT", default=1.0),
                break_stretch=t.input("Break Stretch", "FLOAT", default=0.0))


relax = Tree("PS Relax Pass")
rx_geo = relax.input("Geometry", "GEOMETRY")
rx = solver_inputs(relax)
t = relax
cols = {k: rx[k] for k in ("colliders", "radius", "bounce", "friction")}
links = t.group(link_solve, geometry=rx_geo, enabled=rx["links"], stiffness=rx["link_stiffness"],
                break_stretch=rx["break_stretch"])
geo = links.geometry
hit = t.group(contact, geometry=geo, enabled=rx["particle_collisions"], radius=rx["radius"],
              particle_bounce=rx["particle_bounce"], particle_friction=rx["particle_friction"])
p = t.position()
moved = t.group(move, position=p, delta=hit.push + links.correction, velocity=hit.velocity, **cols)
# only the net move along the link correction becomes velocity (a collider or a contact
# may cancel it; counting the intended move would pump energy in every iteration)
done = t.vector_math("DOT_PRODUCT", moved.position - p, links.correction) / t.math(
    "MAXIMUM", t.vector_math("DOT_PRODUCT", links.correction, links.correction), 1e-12)
link_done = links.correction * t.map_range(done, 0.0, 1.0, 0.0, 1.0)
relax.output("Geometry", t.group(apply, geometry=geo, position=moved.position, velocity=moved.velocity,
                                 link_move=read(t, LINK_DP, "FLOAT_VECTOR") + link_done))

substep = Tree("PS Substep")
ss_geo = substep.input("Geometry", "GEOMETRY")
ss_h = substep.input("Time Step", "FLOAT", default=1.0 / 24.0)
ss_g = substep.input("Gravity", "VECTOR", default=(0.0, 0.0, -9.81))
ss_iter = substep.input("Iterations", "INT", default=8)
ss = solver_inputs(substep)
t = substep
cols = {k: ss[k] for k in ("colliders", "radius", "bounce", "friction")}
# integrate: v' = v + g h, move by v' h (link_dp starts at 0: Link Move is left at 0)
v = read(t, VELOCITY, "FLOAT_VECTOR") + ss_g * ss_h
moved = t.group(move, position=t.position(), delta=v * ss_h, velocity=v, **cols)
stepped = t.group(apply, geometry=ss_geo, position=moved.position, velocity=moved.velocity)
# relaxation: particle contacts and links, Iterations passes
with t.repeat(t.switch(ss["particle_collisions"] | ss["links"], 0, ss_iter), particles=stepped) as it:
    it.set(particles=t.group(relax, geometry=it.particles, **ss))
# the links moved the points: that motion becomes velocity (position based dynamics)
substep.output("Geometry", t.store_named_attribute(
    it.result.particles, name=VELOCITY,
    value=read(t, VELOCITY, "FLOAT_VECTOR") + read(t, LINK_DP, "FLOAT_VECTOR") / ss_h))

# =====================================================================================
# viscosity
# =====================================================================================
neighbour = Tree("PS Neighbour Velocity")
nv_geo = neighbour.input("Geometry", "GEOMETRY")
nv_off = neighbour.input("Offset", "VECTOR", description="Look for the nearest particle around position + offset")
nv_h = neighbour.input("Reach", "FLOAT", default=0.12, description="Weight 1 - distance / reach")
t = neighbour
p, vel = t.position(), read(t, VELOCITY, "FLOAT_VECTOR")
j = t.sample_nearest(nv_geo, sample_position=p + nv_off).index
w = t.math("MAXIMUM", 1.0 - t.vector_math("LENGTH", t.sample_index(nv_geo, value=p, index=j) - p) / nv_h, 0.0)
w = t.switch(is_not_self(t, j), 0.0, w)
neighbour.output("Weighted Difference", (t.sample_index(nv_geo, value=vel, index=j) - vel) * w)
neighbour.output("Weight", w)

viscous = Tree("PS Viscosity")
vs_geo = viscous.input("Geometry", "GEOMETRY")
vs_amount = viscous.input("Viscosity", "FLOAT", default=0.0)
vs_r = viscous.input("Radius", "FLOAT", default=0.03)
t = viscous
acc, wsum = ZERO, 0.0
for d in AXES:  # up to 6 neighbours: the nearest particle around p in each axis direction
    nb = t.group(neighbour, geometry=vs_geo, offset=t.combine_xyz(*(vs_r * 2.0 * c for c in d)), reach=vs_r * 4.0)
    acc = acc + nb.weighted_difference
    wsum = wsum + nb.weight
blended = read(t, VELOCITY, "FLOAT_VECTOR") + acc * (vs_amount / t.math("MAXIMUM", wsum, 1e-6))
viscous.output("Geometry", t.store_named_attribute(vs_geo, name=VELOCITY, value=blended))

# =====================================================================================
# birth: Volume fill, Emit
# =====================================================================================
fill = Tree("PS Volume Fill")
fl_mesh = fill.input("Mesh", "GEOMETRY")
fl_r = fill.input("Radius", "FLOAT", default=0.03)
fl_jit = fill.input("Jitter", "FLOAT", default=0.0)
fl_seed = fill.input("Seed", "INT", default=0)
fl_v = fill.input("Initial Velocity", "VECTOR")
t = fill
spacing = fl_r * 2.0
volume = t.mesh_to_volume(fl_mesh, resolution_mode="Size", voxel_size=fl_r, interior_band_width=spacing)
grid = t.distribute_points_in_volume(volume, mode="Grid", spacing=t.combine_xyz(spacing, spacing, spacing))
grid = t.group(build_links, geometry=grid, spacing=spacing)       # on the exact grid
# jitter: each point moves up to Jitter * spacing / 2 per axis (overlaps are relaxed away)
offset = t.random_value(data_type="FLOAT_VECTOR", min=(-1.0, -1.0, -1.0), max=(1.0, 1.0, 1.0), seed=fl_seed + 7)
grid = t.set_position(grid, offset=offset.value * (fl_r * fl_jit))
grid = t.group(rest_lengths, geometry=grid, minimum=spacing)       # after the jitter
grid = t.store_named_attribute(grid, name=VELOCITY, value=fl_v)
fill.output("Points", t.store_named_attribute(grid, name=AGE, value=0.0))

emit = Tree("PS Emit")
em_mesh = emit.input("Mesh", "GEOMETRY")
em_on = emit.input("Enabled", "BOOLEAN", default=True)
em_rate = emit.input("Rate", "FLOAT", default=200.0)
em_dt = emit.input("Time Step", "FLOAT", default=1.0 / 24.0)
em_speed = emit.input("Normal Speed", "FLOAT", default=1.0)
em_v = emit.input("Initial Velocity", "VECTOR")
em_seed = emit.input("Seed", "INT", default=0)
t = emit
area = t.attribute_statistic(em_mesh, attribute=t.face_area(), domain="FACE").sum  # rate -> density
born = t.distribute_points_on_faces(em_mesh, density=t.switch(em_on, 0.0, em_rate * em_dt / area),
                                    seed=t.scene_time().frame + em_seed)
new = t.store_named_attribute(born.points, name=VELOCITY, value=born.normal * em_speed + em_v)
emit.output("Points", t.store_named_attribute(new, name=AGE, value=0.0))

# =====================================================================================
# display
# =====================================================================================
heat = Tree("PS Heat")
ht_v = heat.input("Value", "FLOAT", description="0 -> blue, 1 -> red")
ht_t = heat.map_range(ht_v, 0.0, 1.0, 0.0, 1.0)  # clamp
heat.output("Color", heat.combine_color("HSV", (1.0 - ht_t) * 0.66, 1.0, 1.0).color)


def line_instances(t, points, selection, vector, length):
    """A unit line (z up) per point, turned along `vector`, `length` long."""
    line = t.curve_line(start=ZERO, end=(0.0, 0.0, 1.0))
    return t.instance_on_points(points, selection=selection, instance=line,
                                rotation=t.align_rotation_to_vector(vector=vector, axis="Z").rotation,
                                scale=t.combine_xyz(1.0, 1.0, length))


def tubes(t, instances, thickness):
    """Lines -> thin mesh tubes, so they show in every render engine."""
    return t.curve_to_mesh(t.realize_instances(instances),
                           profile_curve=t.curve_circle(resolution=4, radius=thickness).curve)


vlines = Tree("PS Velocity Lines")
vl_pts = vlines.input("Points", "GEOMETRY")
vl_scale = vlines.input("Scale", "FLOAT", default=0.05, description="Length per m/s")
vl_thick = vlines.input("Thickness", "FLOAT", default=0.01)
t = vlines
vel = read(t, VELOCITY, "FLOAT_VECTOR")
speed = t.vector_math("LENGTH", vel)
vlines.output("Mesh", tubes(t, line_instances(t, vl_pts, speed > 1e-4, vel, speed * vl_scale), vl_thick))

link_line = Tree("PS Link Line")
lk_pts = link_line.input("Points", "GEOMETRY")
lk_name = link_line.input("Link", "STRING")
t = link_line
j = t.named_attribute(name=lk_name, data_type="INT").attribute
to = t.sample_index(lk_pts, value=t.position(), index=j) - t.position()
link_line.output("Instances", line_instances(t, lk_pts, j >= 0, to, t.vector_math("LENGTH", to)))

llines = Tree("PS Link Lines")
ll_pts = llines.input("Points", "GEOMETRY")
ll_thick = llines.input("Thickness", "FLOAT", default=0.005)
t = llines
parts = [t.group(link_line, points=ll_pts, link=LINK.format(k)).instances
         for k, d in enumerate(DIRS) if d > ZERO]   # each pair once: the "forward" half of the directions
llines.output("Mesh", tubes(t, t.join_geometry(parts), ll_thick))

display = Tree("PS Display")
ds_pts = display.input("Particles", "GEOMETRY")
ds_mode = display.input("Display", "MENU", default="Speed")
ds_max = display.input("Display Max", "FLOAT", default=5.0)
ds_life = display.input("Lifetime", "FLOAT", default=3.0)
ds_r = display.input("Radius", "FLOAT", default=0.03)
ds_vel = display.input("Show Velocity", "BOOLEAN", default=False)
ds_vscale = display.input("Velocity Scale", "FLOAT", default=0.05)
ds_links = display.input("Show Links", "BOOLEAN", default=False)
ds_mat = display.input("Material", "MATERIAL")
t = display
vel = read(t, VELOCITY, "FLOAT_VECTOR")
shade = t.menu_switch(
    ds_mode,
    Speed=t.group(heat, value=t.vector_math("LENGTH", vel) / ds_max).color,
    Age=t.group(heat, value=read(t, AGE, "FLOAT") / ds_life).color,
    Direction=t.combine_color("RGB", *t.separate_xyz(t.vector_math("NORMALIZE", vel) * 0.5 + 0.5)).color,
    Plain=t.combine_color("RGB", 0.8, 0.8, 0.8).color,
)
points = t.store_named_attribute(ds_pts, "FLOAT_COLOR", name=COLOR, value=shade.output)
points = t.set_point_radius(points, radius=ds_r)
parts = [points,
         t.switch(ds_vel, true=t.group(vlines, points=points, scale=ds_vscale, thickness=ds_r * 0.3).mesh),
         t.switch(ds_links, true=t.group(llines, points=points, thickness=ds_r * 0.15).mesh)]
display.output("Geometry", t.set_material(t.join_geometry(parts), material=ds_mat))

# =====================================================================================
# the modifier
# =====================================================================================
g = Tree("ParticleSim")
ptype = g.input("Type", "MENU", default="Emit", description="Emit: from the Emitter's surface. Volume: fill the Emitter's mesh")
emitter = g.input("Emitter", "OBJECT", description="Emit: particles are born on its surface. Volume: its mesh is filled")
collider = g.input("Collision", "OBJECT", description="Collision object, e.g. a floor")
collider_coll = g.input("Collision Collection", "COLLECTION", description="All meshes in it collide")
rate = g.input("Rate", "FLOAT", default=200.0, min=0.0, description="Particles born per second")
speed = g.input("Normal Speed", "FLOAT", default=1.0, description="Initial speed along the emitter normal")
init_vel = g.input("Initial Velocity", "VECTOR", default=(0.0, 0.0, 0.0))
gravity = g.input("Gravity", "VECTOR", default=(0.0, 0.0, -9.81))
bounce = g.input("Bounce", "FLOAT", default=0.4, min=0.0, max=1.0, description="Restitution of the normal velocity")
friction = g.input("Friction", "FLOAT", default=0.5, min=0.0, max=2.0,
                   description="Coulomb friction with colliders (on a slope, > tan(angle) sticks)")
lifetime = g.input("Lifetime", "FLOAT", default=3.0, min=0.0, description="Seconds before a particle dies")
radius = g.input("Radius", "FLOAT", default=0.03, min=0.0)
self_collide = g.input("Particle Collisions", "BOOLEAN", default=True, description="Particles collide with each other")
substeps = g.input("Substeps", "INT", default=1, min=1, max=16,
                   description="Steps per frame; raise for fast impacts and stiff links")
iterations = g.input("Iterations", "INT", default=8, min=1, max=32, description="Particle collision relaxation passes per step")
p_bounce = g.input("Particle Bounce", "FLOAT", default=0.2, min=0.0, max=1.0, description="Restitution between particles")
p_friction = g.input("Particle Friction", "FLOAT", default=0.5, min=0.0, max=2.0,
                     description="Coulomb friction between particles (piles get steeper)")
seed = g.input("Seed", "INT", default=0)
display_mode = g.input("Display", "MENU", default="Speed",
                       description="What the particle color shows (attribute \"color\" for the material)")
display_max = g.input("Display Max", "FLOAT", default=5.0, min=0.0,
                      description="Speed (m/s) shown as red; Age is shown against Lifetime")
show_vectors = g.input("Show Velocity", "BOOLEAN", default=False, description="Draw a line along each velocity")
vector_scale = g.input("Velocity Scale", "FLOAT", default=0.05, min=0.0, description="Line length per m/s")
material = g.input("Material", "MATERIAL", description="Read the \"color\" attribute in it to see the display")
connect = g.input("Connect", "BOOLEAN", default=False,
                  description="Volume: link neighbouring particles (distance constraints), like a soft body")
stiffness = g.input("Link Stiffness", "FLOAT", default=1.0, min=0.0, max=1.0,
                    description="How strongly links keep their rest length (per iteration)")
break_at = g.input("Break Stretch", "FLOAT", default=0.0, min=0.0,
                   description="A link breaks when stretched by this fraction of its length (0: never)")
show_links = g.input("Show Links", "BOOLEAN", default=False, description="Draw the links as lines")
viscosity = g.input("Viscosity", "FLOAT", default=0.0, min=0.0, max=1.0,
                    description="Blend each velocity toward its neighbours' per step (0: none)")
jitter = g.input("Jitter", "FLOAT", default=0.0, min=0.0, max=1.0,
                 description="Volume: random offset of the grid points, as a fraction of the spacing")

# Objects in the simulation object's space ("relative"), so moving them works.
emitter_geo = g.object_info(emitter, transform_space="RELATIVE").geometry
colliders = g.realize_instances(g.join_geometry([
    g.object_info(collider, transform_space="RELATIVE").geometry,
    g.collection_info(collider_coll, transform_space="RELATIVE").instances,
]))

filled = g.group(fill, mesh=emitter_geo, radius=radius, jitter=jitter, seed=seed, initial_velocity=init_vel)
kind = g.menu_switch(ptype, Emit=g.points(count=0), Volume=filled.points)
emitting = kind.emit
links_on = connect & g.boolean_math("NOT", emitting)   # links only in Volume mode

with g.simulation(particles=kind.output) as sim:
    dt = sim.delta_time
    new = g.group(emit, mesh=emitter_geo, enabled=emitting, rate=rate, time_step=dt, normal_speed=speed,
                  initial_velocity=init_vel, seed=seed)
    alive = g.join_geometry([sim.particles, new.points])

    solver = dict(colliders=colliders, radius=radius, bounce=bounce, friction=friction,
                  particle_collisions=self_collide, particle_bounce=p_bounce, particle_friction=p_friction,
                  links=links_on,
                  link_stiffness=stiffness, break_stretch=break_at)
    with g.repeat(substeps, particles=alive) as sub:
        sub.set(particles=g.group(substep, geometry=sub.particles, time_step=dt / substeps, gravity=gravity,
                                  iterations=iterations, **solver))

    flowing = g.group(viscous, geometry=sub.result.particles, viscosity=viscosity, radius=radius)
    aged = g.store_named_attribute(flowing.geometry, name=AGE, value=read(g, AGE, "FLOAT") + dt)
    dead = (read(g, AGE, "FLOAT") > lifetime) & emitting      # Volume particles live forever
    sim.set(particles=g.delete_geometry(aged, selection=dead, domain="POINT"))

g.output("Geometry", g.group(display, particles=sim.result.particles, display=display_mode,
                             display_max=display_max, lifetime=lifetime, radius=radius,
                             show_velocity=show_vectors, velocity_scale=vector_scale,
                             show_links=show_links & links_on, material=material).geometry)
main = g
