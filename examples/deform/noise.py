"""Library nodes: several nodes from one file (`nodes = [...]`)."""
from gnscript import Tree


def displace(name, along_normal):
    g = Tree(name)
    geo = g.input("Geometry")
    amp = g.input("Amplitude", "FLOAT", default=0.2)
    scale = g.input("Scale", "FLOAT", default=2.0)
    n = g.noise_texture(vector=g.position(), scale=scale)
    if along_normal:
        offset = g.normal() * ((n.factor - 0.5) * amp * 2)
    else:
        offset = (n.color - 0.5) * amp * 2
    g.output("Geometry", g.set_position(geo, offset=offset))
    return g


nodes = [displace("Noise Inflate", True), displace("Noise Jitter", False)]
