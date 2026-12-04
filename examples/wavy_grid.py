"""Noise-displaced grid with exposed Size / Amplitude inputs."""
from gnscript import Tree

g = Tree("WavyGrid")
size = g.input("Size", "FLOAT", default=4.0, min=0.1)
amp = g.input("Amplitude", "FLOAT", default=0.4)
res = g.input("Resolution", "INT", default=80, min=2)

grid = g.grid(size_x=size, size_y=size, vertices_x=res, vertices_y=res)
noise = g.noise_texture(vector=g.position(), scale=1.5, detail=4)
offset = g.combine_xyz(z=(noise.factor - 0.5) * amp * 2)
surface = g.set_position(grid, offset=offset)

g.output("Geometry", g.set_shade_smooth(surface))
main = g
