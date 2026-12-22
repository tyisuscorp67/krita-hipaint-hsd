import io
import json
import os
import struct
import time
import unicodedata
import zipfile
import zlib

from krita import Extension, Krita

try:
    from PyQt5.QtCore import QBuffer, QIODevice
    from PyQt5.QtWidgets import QFileDialog, QMessageBox
except ImportError:
    from PyQt6.QtCore import QBuffer, QIODevice
    from PyQt6.QtWidgets import QFileDialog, QMessageBox

_WRITE_ONLY = (
    QIODevice.OpenModeFlag.WriteOnly
    if hasattr(QIODevice, "OpenModeFlag")
    else QIODevice.WriteOnly
)

_CRC_TABLE = []
for _i in range(256):
    _c = _i
    for _ in range(8):
        _c = (_c >> 1) ^ 0xEDB88320 if (_c & 1) else (_c >> 1)
    _CRC_TABLE.append(_c)


class ZipCryptoWriter:
    """Standard ZIP writer with legacy PKWARE ZipCrypto encryption for HiPaint."""

    def __init__(self, password: bytes):
        self.password = password
        self.entries = []
        self.buffer = io.BytesIO()

    def _encrypt_payload(self, deflated: bytes, crc: int) -> bytes:
        k0, k1, k2 = 0x12345678, 0x23456789, 0x34567890

        def update_keys(b: int):
            nonlocal k0, k1, k2
            k0 = ((k0 >> 8) ^ _CRC_TABLE[(k0 ^ b) & 0xFF]) & 0xFFFFFFFF
            k1 = (k1 + (k0 & 0xFF)) & 0xFFFFFFFF
            k1 = (k1 * 134775813 + 1) & 0xFFFFFFFF
            k2 = ((k2 >> 8) ^ _CRC_TABLE[(k2 ^ ((k1 >> 24) & 0xFF)) & 0xFF]) & 0xFFFFFFFF

        def encode_byte(b: int) -> int:
            temp = (k2 | 2) & 0xFFFF
            t = ((temp * (temp ^ 1)) >> 8) & 0xFF
            update_keys(b)
            return b ^ t

        for pb in self.password:
            update_keys(pb)

        header = os.urandom(11) + bytes([(crc >> 24) & 0xFF])
        out = bytearray(len(header) + len(deflated))
        idx = 0
        for hb in header:
            out[idx] = encode_byte(hb)
            idx += 1
        for db in deflated:
            out[idx] = encode_byte(db)
            idx += 1
        return bytes(out)

    def add_file(self, arcname: str, data: bytes):
        name_bytes = arcname.encode("utf-8")
        crc = zlib.crc32(data) & 0xFFFFFFFF
        uncomp_size = len(data)
        comp = zlib.compressobj(6, zlib.DEFLATED, -15)
        deflated = comp.compress(data) + comp.flush()
        payload = self._encrypt_payload(deflated, crc)
        comp_size = len(payload)

        lt = time.localtime()
        dos_date = ((max(lt.tm_year, 1980) - 1980) << 9) | (lt.tm_mon << 5) | lt.tm_mday
        dos_time = (lt.tm_hour << 11) | (lt.tm_min << 5) | (lt.tm_sec // 2)

        offset = self.buffer.tell()
        local_hdr = struct.pack(
            "<IHHHHHIIIHH",
            0x04034B50, 20, 0x0801, 8, dos_time, dos_date,
            crc, comp_size, uncomp_size, len(name_bytes), 0,
        )
        self.buffer.write(local_hdr)
        self.buffer.write(name_bytes)
        self.buffer.write(payload)
        self.entries.append((name_bytes, dos_time, dos_date, crc, comp_size, uncomp_size, offset))

    def to_bytes(self) -> bytes:
        cd_offset = self.buffer.tell()
        for name_bytes, dos_time, dos_date, crc, comp_size, uncomp_size, offset in self.entries:
            cd_hdr = struct.pack(
                "<IHHHHHHIIIHHHHHII",
                0x02014B50, 20, 20, 0x0801, 8, dos_time, dos_date,
                crc, comp_size, uncomp_size, len(name_bytes),
                0, 0, 0, 0, 0, offset,
            )
            self.buffer.write(cd_hdr)
            self.buffer.write(name_bytes)
        cd_size = self.buffer.tell() - cd_offset
        count = len(self.entries)
        eocd = struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, count, count, cd_size, cd_offset, 0)
        self.buffer.write(eocd)
        return self.buffer.getvalue()


BLEND_MAP = {
    "normal": 0, "multiply": 1, "screen": 2, "overlay": 3,
    "darken": 4, "lighten": 5, "color_dodge": 6, "color_burn": 7,
    "hard_light": 8, "soft_light": 9, "difference": 10, "exclusion": 11,
    "hue": 12, "saturation": 13, "color": 14, "luminize": 15, "add": 16,
}
INV_BLEND_MAP = {v: k for k, v in BLEND_MAP.items()}


def _resolve_existing_path(path: str) -> str:
    """Resolve NFC/NFD Unicode filename mismatches (e.g. accented names from Android)."""
    if os.path.exists(path):
        return path
    for form in ("NFC", "NFD"):
        candidate = unicodedata.normalize(form, path)
        if os.path.exists(candidate):
            return candidate
    folder, target_name = os.path.split(path)
    if os.path.isdir(folder):
        norm_target = unicodedata.normalize("NFC", target_name)
        for entry in os.listdir(folder):
            if unicodedata.normalize("NFC", entry) == norm_target:
                return os.path.join(folder, entry)
    return path


def _empty_layer_zip() -> bytes:
    raw_bin = struct.pack("<4sHHHH", b"VER\x01", 0, 0, 1, 1) + b"\x00\x00\x00\x00"
    inner_buf = io.BytesIO()
    with zipfile.ZipFile(inner_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("zip", raw_bin)
    return inner_buf.getvalue()


def _collect_nodes(nodes, parent_fid=-3, counter=None):
    if counter is None:
        counter = [1]
    items = []
    for node in nodes:
        ntype = node.type()
        if ntype == "grouplayer":
            group_fid = counter[0]
            counter[0] += 1
            items.extend(_collect_nodes(node.childNodes(), group_fid, counter))
            items.append((node, True, group_fid, parent_fid))
        elif ntype in ("paintlayer", "vectorlayer", "filelayer", "clonelayer", "filllayer"):
            layer_fid = counter[0]
            counter[0] += 1
            items.append((node, False, layer_fid, parent_fid))
    return items


def _encode_layer_zip(node, width: int, height: int) -> bytes:
    bgra = node.projectionPixelData(0, 0, width, height)
    rgba = bytearray(bgra)
    rgba[0::4], rgba[2::4] = rgba[2::4], rgba[0::4]

    # Flip vertically to match HiPaint's bottom-left OpenGL origin
    row_len = width * 4
    flipped = bytearray(len(rgba))
    for y in range(height):
        flipped[(height - 1 - y) * row_len : (height - y) * row_len] = rgba[y * row_len : (y + 1) * row_len]
    rgba = flipped

    alpha = rgba[3::4]
    zero_row = bytes(width)
    min_y = -1
    for y in range(height):
        if alpha[y * width : (y + 1) * width] != zero_row:
            min_y = y
            break
    if min_y == -1:
        return _empty_layer_zip()

    max_y = min_y
    for y in range(height - 1, min_y - 1, -1):
        if alpha[y * width : (y + 1) * width] != zero_row:
            max_y = y
            break

    min_x, max_x = width, 0
    for y in range(min_y, max_y + 1):
        row_a = alpha[y * width : (y + 1) * width]
        if row_a != zero_row:
            left = width - len(row_a.lstrip(b"\x00"))
            right = len(row_a.rstrip(b"\x00")) - 1
            if left < min_x:
                min_x = left
            if right > max_x:
                max_x = right

    crop_w = max_x - min_x + 1
    crop_h = max_y - min_y + 1
    header = struct.pack("<4sHHHH", b"VER\x01", min_x, min_y, crop_w, crop_h)
    out = bytearray(12 + crop_w * crop_h * 4)
    out[0:12] = header

    row_bytes = crop_w * 4
    for r in range(crop_h):
        src = ((min_y + r) * width + min_x) * 4
        dst = 12 + r * row_bytes
        out[dst : dst + row_bytes] = rgba[src : src + row_bytes]

    inner_buf = io.BytesIO()
    with zipfile.ZipFile(inner_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("zip", bytes(out))
    return inner_buf.getvalue()


def _decode_layer_to_node(node, inner_zip_bytes: bytes, canvas_w: int, canvas_h: int):
    with zipfile.ZipFile(io.BytesIO(inner_zip_bytes), "r") as zf:
        raw = zf.read("zip")
    if len(raw) < 12 or raw[:4] != b"VER\x01":
        return
    _, fx, fy, fw, fh = struct.unpack("<4sHHHH", raw[:12])
    expected = 12 + fw * fh * 4
    if fw <= 0 or fh <= 0 or len(raw) < expected:
        return

    rgba = bytearray(raw[12:expected])
    rgba[0::4], rgba[2::4] = rgba[2::4], rgba[0::4]

    row_bytes = fw * 4
    flipped = bytearray(len(rgba))
    for r in range(fh):
        flipped[(fh - 1 - r) * row_bytes : (fh - r) * row_bytes] = rgba[r * row_bytes : (r + 1) * row_bytes]

    krita_y = canvas_h - fy - fh
    node.setPixelData(bytes(flipped), fx, krita_y, fw, fh)


def _build_preview_png(doc, width: int, height: int) -> bytes:
    scale = min(1.0, 512.0 / max(width, height, 1))
    tw, th = max(1, int(width * scale)), max(1, int(height * scale))
    qimg = doc.thumbnail(tw, th)
    qbuf = QBuffer()
    qbuf.open(_WRITE_ONLY)
    qimg.save(qbuf, "PNG")
    data = bytes(qbuf.data())
    qbuf.close()
    return data


class ExportHiPaintExtension(Extension):
    def __init__(self, parent):
        super().__init__(parent)

    def setup(self):
        pass

    def createActions(self, window):
        act_exp = window.createAction(
            "export_hipaint_hsd", "Export to HiPaint (.hsd)...", "tools/scripts"
        )
        act_exp.triggered.connect(self.export_hsd)

        act_imp = window.createAction(
            "import_hipaint_hsd", "Import from HiPaint (.hsd)...", "tools/scripts"
        )
        act_imp.triggered.connect(self.import_hsd)

    def export_hsd(self):
        app = Krita.instance()
        doc = app.activeDocument()
        if not doc:
            QMessageBox.warning(None, "Export .hsd", "No active document open.")
            return

        default_name = os.path.splitext(doc.fileName() or "artwork")[0] + ".hsd"
        save_path, _ = QFileDialog.getSaveFileName(
            None, "Export Project for HiPaint", default_name, "HiPaint Project (*.hsd)"
        )
        if not save_path:
            return
        if not save_path.lower().endswith(".hsd"):
            save_path += ".hsd"

        temp_doc = None
        work_doc = doc
        try:
            if doc.colorModel() != "RGBA" or doc.colorDepth() != "U8":
                temp_doc = doc.clone()
                temp_doc.setColorSpace("RGBA", "U8", "sRGB-elle-V2-srgbtrc.icc")
                work_doc = temp_doc

            width, height = work_doc.width(), work_doc.height()
            items = _collect_nodes(work_doc.topLevelNodes())
            if not items:
                QMessageBox.warning(None, "Export .hsd", "Document has no exportable layers.")
                return

            hsd_json = {
                "version": 1,
                "dispname": os.path.splitext(os.path.basename(save_path))[0],
                "os_flag": "KRITA_DESKTOP",
                "appver": "6.4.5",
            }
            layer_metas = []
            for idx, (node, is_group, fid, parent_fid) in enumerate(items):
                lock_alpha = (not is_group) and hasattr(node, "alphaLocked") and node.alphaLocked()
                collapsed = is_group and hasattr(node, "collapsed") and node.collapsed()
                layer_metas.append({
                    "id": idx,
                    "name": node.name() or f"_layer_{fid}",
                    "visible": bool(node.visible()),
                    "opacity": round(node.opacity() / 255.0, 4),
                    "lock-opacity": bool(lock_alpha),
                    "blend": BLEND_MAP.get(node.blendingMode(), 0),
                    "clip": False if is_group else bool(node.inheritAlpha()),
                    "lock-layer": bool(node.locked()),
                    "bihuacount": 1, "duration": 1, "filename-id": fid,
                    "is-foreground": False, "is-background": False,
                    "bean-type": 1 if is_group else 0,
                    "is-3d": False, "is-penlayer": False,
                    "parent-id": parent_fid, "group-collapse": bool(collapsed),
                    "copynameid": 0, "copylayerid": -1,
                })

            project_json = {
                "bounds": {
                    "canvas-width": width, "canvas-height": height,
                    "crop-left": 0, "crop-top": 0, "crop-right": width, "crop-bottom": height,
                },
                "layers": layer_metas,
                "background": {"bg-visible": True, "bg-color": -1, "draw-color": -16767745},
                "camera": {
                    "canvas-matrix": [1, 0, 0, 0, 1, 0, 0, 0, 1],
                    "screen-angle": 0, "surfaceWidth": width, "surfaceHeight": height,
                    "zoom-lock-angle": 0, "zoom-lock-scale": 0,
                },
                "selected-layer": len(items), "ref-layer": -1,
                "work-createtime": int(time.time() * 1000),
                "work-durition": 1, "work-drawcnt": 1,
                "work-ppi": int(work_doc.resolution()), "version": 1,
            }

            outer = ZipCryptoWriter(b"huion2018")
            outer.add_file("temp/hsd.json", json.dumps(hsd_json, ensure_ascii=False).encode("utf-8"))
            outer.add_file("temp/project.json", json.dumps(project_json, ensure_ascii=False).encode("utf-8"))
            outer.add_file("temp/preview.png", _build_preview_png(work_doc, width, height))

            for node, is_group, fid, _ in items:
                data = _empty_layer_zip() if is_group else _encode_layer_zip(node, width, height)
                outer.add_file(f"temp/flayer_{fid}", data)

            with open(save_path, "wb") as f:
                f.write(outer.to_bytes())

            QMessageBox.information(
                None, "Export .hsd", f"Successfully exported ({len(items)} items): " + save_path
            )
        except Exception as exc:
            QMessageBox.critical(None, "Error exporting .hsd", str(exc))
        finally:
            if temp_doc is not None:
                temp_doc.close()

    def import_hsd(self):
        open_path, _ = QFileDialog.getOpenFileName(
            None, "Open HiPaint File", "", "HiPaint Project (*.hsd *.hsb);;All Files (*)"
        )
        if not open_path:
            return

        try:
            open_path = _resolve_existing_path(open_path)
            with zipfile.ZipFile(open_path, "r") as outer_zf:
                proj_raw = outer_zf.read("temp/project.json", pwd=b"huion2018")
                project = json.loads(proj_raw.decode("utf-8"))

                bounds = project.get("bounds", {})
                width = int(bounds.get("canvas-width", 1024))
                height = int(bounds.get("canvas-height", 1024))
                ppi = float(project.get("work-ppi", 300))
                title = os.path.splitext(os.path.basename(open_path))[0]

                app = Krita.instance()
                doc = app.createDocument(width, height, title, "RGBA", "U8", "", ppi)
                root = doc.rootNode()
                for old_node in list(root.childNodes()):
                    root.removeChildNode(old_node)

                bg = project.get("background", {})
                if bg.get("bg-visible", True):
                    argb = int(bg.get("bg-color", -1)) & 0xFFFFFFFF
                    a, r, g, b = (argb >> 24) & 0xFF, (argb >> 16) & 0xFF, (argb >> 8) & 0xFF, argb & 0xFF
                    bg_node = doc.createNode("Background", "paintlayer")
                    root.addChildNode(bg_node, None)
                    bg_node.setPixelData(bytes([b, g, r, a]) * (width * height), 0, 0, width, height)

                nodes_by_fid = {}
                ordered_entries = []
                for item in project.get("layers", []):
                    fid = int(item.get("filename-id", -1))
                    if fid < 0:
                        continue
                    name = item.get("name") or f"Layer {fid}"
                    is_group = int(item.get("bean-type", 0)) == 1
                    if is_group:
                        node = doc.createGroupLayer(name)
                    else:
                        node = doc.createNode(name, "paintlayer")
                        try:
                            inner_bytes = outer_zf.read(f"temp/flayer_{fid}", pwd=b"huion2018")
                            _decode_layer_to_node(node, inner_bytes, width, height)
                        except KeyError:
                            pass

                    node.setVisible(bool(item.get("visible", True)))
                    op = float(item.get("opacity", 1.0))
                    node.setOpacity(max(0, min(255, int(round(op * 255)))))
                    node.setBlendingMode(INV_BLEND_MAP.get(int(item.get("blend", 0)), "normal"))
                    node.setLocked(bool(item.get("lock-layer", False)))
                    if not is_group:
                        node.setInheritAlpha(bool(item.get("clip", False)))
                        if hasattr(node, "setAlphaLocked"):
                            node.setAlphaLocked(bool(item.get("lock-opacity", False)))
                    elif hasattr(node, "setCollapsed"):
                        node.setCollapsed(bool(item.get("group-collapse", False)))

                    nodes_by_fid[fid] = node
                    ordered_entries.append((int(item.get("parent-id", -3)), node))

                for parent_fid, node in ordered_entries:
                    parent = nodes_by_fid.get(parent_fid, root)
                    parent.addChildNode(node, None)

                win = app.activeWindow()
                if win:
                    win.addView(doc)
                doc.refreshProjection()
        except Exception as exc:
            QMessageBox.critical(None, "Error importing .hsd", str(exc))
