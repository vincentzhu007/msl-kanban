"""Replay the single operator and parameters extracted from each measured Daily OMC."""

import hashlib
import json
import math
import re
import struct
import sys
from pathlib import Path

import numpy as np
import onnx
from onnx import numpy_helper

ROOT = Path("/work")


def digest(p):
    h = hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def var(data, i):
    value = 0
    for n in range(10):
        a = data[i + n]
        value |= (a & 127) << (7 * n)
        if a < 128:
            return value, i + n + 1
    raise ValueError("Invalid protobuf varint")


def attr(blob, key, wire):
    marker = bytes([10, len(key)]) + key.encode() + b"\x12"
    found = []
    for match in re.finditer(re.escape(marker), blob):
        length, pos = var(blob, match.end())
        entry = blob[pos : pos + length]
        if not entry or entry[0] != wire:
            continue
        value, off = var(entry, 1)
        if wire == 0x3A and off + value == len(entry):
            found.append(entry[off:])
        if wire == 0x18 and off == len(entry):
            found.append(value)
    if len(set(found)) != 1:
        raise ValueError((key, "ambiguous/missing operator metadata", len(found)))
    return found[0]


def launch(folder):
    out = ROOT / "replay" / folder.name
    out.mkdir(parents=True, exist_ok=True)
    cap = json.loads((folder / "capture.json").read_text())
    op = cap["operator"]
    om = folder / cap["omc"]
    if digest(om) != cap["omc_sha256"]:
        raise ValueError("Different OMC")
    blob = om.read_bytes()
    candidate = []
    for m in re.finditer(b"\x7fELF\x02\x01", blob):
        i = m.start()
        size, num = struct.unpack_from("<HH", blob, i + 58)
        sh = struct.unpack_from("<Q", blob, i + 40)[0]
        length = sh + size * num
        if not sh or size != 64 or not num or length > len(blob) - i:
            continue
        elf = blob[i : i + length]
        symbols = set(
            re.findall(
                rb"te_" + op.lower().encode() + rb"_gen_\w+?__kernel\d+(?=\x00)", elf
            )
        )
        if symbols:
            (symbol,) = symbols
            candidate.append((elf, symbol.decode()))
    ((elf, symbol),) = candidate
    (out / "kernel.o").write_bytes(elf)
    tile = attr(blob, "op_tiling_data", 0x3A)
    key = attr(blob, "op_tiling_key", 0x18)
    blocks = attr(blob, "op_tiling_blockdim", 0x18)
    workspaces = attr(blob, "op_tiling_workspace_data", 0x3A)
    workspace = (16 << 20) + sum(v[0] for v in struct.iter_unpack("<Q", workspaces))
    (graph_path,) = folder.glob("*.onnx")
    graph = onnx.load(str(graph_path)).graph
    (node,) = [n for n in graph.node if n.op_type == op]
    tensors = {t.name: t for t in graph.initializer}
    inp = {t.name: (folder / f) for t, f in zip(graph.input, cap["inputs"])}
    infos = {
        t.name: t.type.tensor_type
        for t in [*graph.input, *graph.output, *graph.value_info]
    }
    args = {"inputs": [], "outputs": []}
    data = out / "data"
    data.mkdir(exist_ok=True)
    for side, names in [("inputs", node.input), ("outputs", node.output)]:
        for j, name in enumerate(names):
            path = data / f"{side}{j}.bin"
            if name in tensors:
                arr = numpy_helper.to_array(tensors[name])
                arr.tofile(path)
                dt = arr.dtype
                shape = list(arr.shape)
            else:
                typ = infos[name]
                dt = np.dtype(onnx.helper.tensor_dtype_to_np_dtype(typ.elem_type))
                shape = [x.dim_value for x in typ.shape.dim]
                if not all(shape):
                    raise ValueError((name, shape))
                if side == "inputs":
                    if not path.is_symlink():
                        path.symlink_to(inp[name])
                else:
                    with path.open("wb") as f:
                        f.truncate(math.prod(shape) * dt.itemsize)
            if math.prod(shape) * dt.itemsize != path.stat().st_size:
                raise ValueError((name, shape, dt, path.stat().st_size))
            spec = {"bytes": path.stat().st_size}
            if side == "inputs":
                spec["file"] = str(path)
            args[side].append(spec)
    (out / "tiling.bin").write_bytes(tile)
    ident = {
        "operator": op,
        "nodeid": cap["nodeid"],
        "omc_sha256": digest(om),
        "kernel_sha256": digest(out / "kernel.o"),
        "entry_point": symbol,
        "tiling_key": key,
        "block_dim": blocks,
        "tiling_sha256": hashlib.sha256(tile).hexdigest(),
    }
    from pipesim_trace import simulate

    ident["model_sha256"] = digest(ROOT / "pipesim.tar")
    case = dict(
        **args,
        entry=symbol,
        tiling=tile,
        tiling_key=key,
        block_dim=blocks,
        workspace_bytes=workspace,
        elf_sha256=ident["kernel_sha256"],
        tiling_sha256=ident["tiling_sha256"],
    )
    result = simulate(out / "kernel.o", case, folder / "export", ident)
    print(
        op,
        "PipeSim",
        result["cycles"],
        result["scope"],
        result["stop_reason"],
        flush=True,
    )


if __name__ == "__main__":
    launch(ROOT / "results" / sys.argv[1])
