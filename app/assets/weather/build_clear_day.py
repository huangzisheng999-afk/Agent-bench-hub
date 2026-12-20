"""Generate Tk's two raster layers from Meteocons clear-day.svg.

Run this only when the asset changes; FontTools is not a runtime dependency.
"""
from pathlib import Path
from xml.etree import ElementTree as ET

from fontTools.pens.basePen import BasePen
from fontTools.svgLib.path import parse_path
from PIL import Image, ImageColor, ImageDraw


class RayPen(BasePen):
    def __init__(self):
        super().__init__()
        self.points = []

    def _moveTo(self, p):
        self.points.append(p)

    _lineTo = _moveTo

    def _curveToOne(self, b, c, d):
        a = self.points[-1]
        for step in range(1, 17):
            t = step / 16
            u = 1 - t
            self.points.append(tuple(
                u**3 * p + 3*u*u*t * q + 3*u*t*t * r + t**3 * s
                for p, q, r, s in zip(a, b, c, d)))


def main():
    folder = Path(__file__).resolve().parent
    svg = ET.parse(folder / 'clear-day.svg').getroot()
    by_id = {element.get('id'): element for element in svg.iter()}
    scale = 8
    size = 128 * scale

    def layer():
        image = Image.new('RGBA', (size, size))
        return image, ImageDraw.Draw(image)

    def save(image, name):
        image.reduce(4).save(folder / f'clear-day-{name}.png')

    rays, draw = layer()
    for ray in by_id['Rays']:
        if ray.tag.endswith('}path'):
            pen = RayPen()
            parse_path(ray.attrib['d'], pen)
            draw.polygon([(x * scale, y * scale) for x, y in pen.points],
                         fill=ray.get('fill'))
    save(rays, 'rays')

    core = by_id['Core']
    x, y = (float(core.get(attr)) * scale for attr in ('cx', 'cy'))
    # The original 19.5-unit circle has a 1-unit outline centered on its edge.
    radius = (float(core.get('r')) + .5) * scale
    gradient = by_id[core.get('fill')[5:-1]]
    top, bottom = (float(gradient.get(attr)) * scale for attr in ('y1', 'y2'))
    first, last = (ImageColor.getrgb(stop.get('stop-color')) for stop in gradient)
    image, draw = layer()
    draw.ellipse((x - radius, y - radius, x + radius, y + radius),
                 fill=core.get('stroke'))
    inside = radius - scale
    for row in range(round(y - inside), round(y + inside)):
        dy = row + .5 - y
        half = (inside**2 - dy**2)**.5
        t = max(0, min(1, (row + .5 - top) / (bottom - top)))
        color = tuple(round(a + (b - a) * t) for a, b in zip(first, last))
        draw.line((x - half, row, x + half, row), fill=color)
    save(image, 'core')


if __name__ == '__main__':
    main()
