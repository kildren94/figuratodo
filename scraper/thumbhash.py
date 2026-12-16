"""ThumbHash: vista previa de una imagen en ~25 bytes.

Traducción a Python del codificador de Evan Wallace (https://github.com/evanw/thumbhash, licencia MIT).
El sitio la decodifica en el navegador (docs/index.html) para mostrar una versión borrosa mientras llega la foto.
"""
import base64
from math import cos, pi, floor


def _round(x):          # Math.round de JavaScript (no el redondeo bancario de Python)
    return int(floor(x + 0.5))


def rgba_to_thumbhash(w, h, rgba):
    """w, h ≤ 100; rgba: bytes con 4 canales por pixel. Devuelve bytes."""
    if w > 100 or h > 100:
        raise ValueError(f"{w}x{h} no cabe en 100x100")
    n = w * h
    avg_r = avg_g = avg_b = avg_a = 0.0
    for i in range(n):
        j = i * 4
        alpha = rgba[j + 3] / 255
        avg_r += alpha / 255 * rgba[j]
        avg_g += alpha / 255 * rgba[j + 1]
        avg_b += alpha / 255 * rgba[j + 2]
        avg_a += alpha
    if avg_a:
        avg_r /= avg_a
        avg_g /= avg_a
        avg_b /= avg_a
    has_alpha = avg_a < n
    l_limit = 5 if has_alpha else 7
    lx = max(1, _round(l_limit * w / max(w, h)))
    ly = max(1, _round(l_limit * h / max(w, h)))
    L, P, Q, A = [0.0] * n, [0.0] * n, [0.0] * n, [0.0] * n
    for i in range(n):
        j = i * 4
        alpha = rgba[j + 3] / 255
        r = avg_r * (1 - alpha) + alpha / 255 * rgba[j]
        g = avg_g * (1 - alpha) + alpha / 255 * rgba[j + 1]
        b = avg_b * (1 - alpha) + alpha / 255 * rgba[j + 2]
        L[i] = (r + g + b) / 3
        P[i] = (r + g) / 2 - b
        Q[i] = r - g
        A[i] = alpha

    cos_x = {}
    cos_y = {}

    def encode_channel(channel, nx, ny):
        dc, ac, scale = 0.0, [], 0.0
        for cy in range(ny):
            cx = 0
            while cx * ny < nx * (ny - cy):
                fx = cos_x.get(cx)
                if fx is None:
                    fx = cos_x[cx] = [cos(pi / w * cx * (x + 0.5)) for x in range(w)]
                fy = cos_y.get(cy)
                if fy is None:
                    fy = cos_y[cy] = [cos(pi / h * cy * (y + 0.5)) for y in range(h)]
                f = 0.0
                for y in range(h):
                    fyy, row = fy[y], y * w
                    for x in range(w):
                        f += channel[x + row] * fx[x] * fyy
                f /= n
                if cx or cy:
                    ac.append(f)
                    scale = max(scale, abs(f))
                else:
                    dc = f
                cx += 1
        if scale:
            ac = [0.5 + 0.5 / scale * f for f in ac]
        return dc, ac, scale

    l_dc, l_ac, l_scale = encode_channel(L, max(3, lx), max(3, ly))
    p_dc, p_ac, p_scale = encode_channel(P, 3, 3)
    q_dc, q_ac, q_scale = encode_channel(Q, 3, 3)
    if has_alpha:
        a_dc, a_ac, a_scale = encode_channel(A, 5, 5)
    is_landscape = w > h
    header24 = (_round(63 * l_dc) | (_round(31.5 + 31.5 * p_dc) << 6) | (_round(31.5 + 31.5 * q_dc) << 12)
                | (_round(31 * l_scale) << 18) | (int(has_alpha) << 23))
    header16 = ((ly if is_landscape else lx) | (_round(63 * p_scale) << 3) | (_round(63 * q_scale) << 9)
                | (int(is_landscape) << 15))
    out = [header24 & 255, (header24 >> 8) & 255, header24 >> 16, header16 & 255, header16 >> 8]
    ac_start = 6 if has_alpha else 5
    if has_alpha:
        out.append(_round(15 * a_dc) | (_round(15 * a_scale) << 4))
    idx = 0
    for ac in ([l_ac, p_ac, q_ac, a_ac] if has_alpha else [l_ac, p_ac, q_ac]):
        for f in ac:
            pos = ac_start + (idx >> 1)
            while len(out) <= pos:
                out.append(0)
            out[pos] |= _round(15 * f) << ((idx & 1) << 2)
            idx += 1
    return bytes(out)


def image_to_thumbhash(img):
    """img: imagen de Pillow. Devuelve el ThumbHash en base64."""
    im = img.convert("RGBA")
    im.thumbnail((48, 48))   # suficiente para una vista borrosa, y mucho más rápido que 100x100
    return base64.b64encode(rgba_to_thumbhash(im.width, im.height, im.tobytes())).decode()
