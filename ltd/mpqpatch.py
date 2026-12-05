"""Замена одного файла в MPQ-архиве карты без пересборки архива.

Нужна для защищённых карт, которые StormLib открывает только для чтения (Legion TD Mega 3.43). Новый файл
дописывается в конец карты несжатым, а запись в таблице блоков переставляется на него. Остальное содержимое
архива не трогается. Формат: MPQ версии 0 (таблицы зашифрованы известными ключами).
"""

from __future__ import annotations

import struct
from pathlib import Path

_MASK = 0xFFFFFFFF


def _crypt_table() -> list[int]:
    table, seed = [0] * 0x500, 0x00100001
    for i in range(0x100):
        for j in range(5):
            seed = (seed * 125 + 3) % 0x2AAAAB
            hi = (seed & 0xFFFF) << 16
            seed = (seed * 125 + 3) % 0x2AAAAB
            table[i + j * 0x100] = hi | (seed & 0xFFFF)
    return table


_T = _crypt_table()


def _hash(name: str, kind: int) -> int:
    s1, s2 = 0x7FED7FED, 0xEEEEEEEE
    for ch in name.upper().encode("latin-1"):
        s1 = (_T[(kind << 8) + ch] ^ (s1 + s2)) & _MASK
        s2 = (ch + s1 + s2 + (s2 << 5) + 3) & _MASK
    return s1


def _crypt(data: bytes, key: int, decrypt: bool) -> bytes:
    s2, out = 0xEEEEEEEE, []
    for (v,) in struct.iter_unpack("<I", data):
        s2 = (s2 + _T[0x400 + (key & 0xFF)]) & _MASK
        r = v ^ ((key + s2) & _MASK)
        plain = r if decrypt else v
        key = (((~key << 21) + 0x11111111) | (key >> 11)) & _MASK
        s2 = (plain + s2 + (s2 << 5) + 3) & _MASK
        out.append(r)
    return struct.pack(f"<{len(out)}I", *out)


def replace_file(path: Path, name: str, data: bytes) -> None:
    """Заменить файл `name` в архиве карты `path` на `data` (файл должен уже быть в архиве)."""
    raw = bytearray(path.read_bytes())
    base = raw.find(b"MPQ\x1a")
    if base < 0:
        raise ValueError("в файле нет MPQ-архива")
    _, _, _, version, _, hash_pos, block_pos, hash_n, block_n = struct.unpack_from("<4sIIHHIIII", raw, base)
    if version != 0:
        raise ValueError(f"MPQ версии {version} не поддерживается")
    hashes = _crypt(bytes(raw[base + hash_pos:base + hash_pos + hash_n * 16]), _hash("(hash table)", 3), True)
    a, b = _hash(name, 1), _hash(name, 2)
    i = start = _hash(name, 0) % hash_n
    block = None
    while True:
        ha, hb, _, _, index = struct.unpack_from("<IIHHI", hashes, i * 16)
        if index == 0xFFFFFFFF:  # пустая ячейка: файла нет
            break
        if ha == a and hb == b and index < block_n:
            block = index
            break
        i = (i + 1) % hash_n
        if i == start:
            break
    if block is None:
        raise FileNotFoundError(f"{name} нет в архиве")
    at = base + block_pos
    blocks = bytearray(_crypt(bytes(raw[at:at + block_n * 16]), _hash("(block table)", 3), True))
    while len(raw) % 4:
        raw.append(0)
    offset = len(raw) - base
    struct.pack_into("<IIII", blocks, block * 16, offset, len(data), len(data), 0x80000000)  # существует, не сжат
    raw[at:at + block_n * 16] = _crypt(bytes(blocks), _hash("(block table)", 3), False)
    raw += data
    path.write_bytes(raw)
