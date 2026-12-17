#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
规则包加解密（纯标准库）。

设计目标是「提高复制成本」，不是「绝对不可破解」：
规则包经 PBKDF2 派生密钥 + CTM 流加密 + HMAC 校验，并**绑定企业 corp_id**。
拿到包的人没有 corp_id 解不开；换到别的企业账号也解不开。
有心的逆向仍然可以还原算法拿到主密钥——这是任何本地方案的共同上限，
真正的护城河在上层（规则体系本身 + 客户关系），不在这一层。

包格式（二进制）：
    magic  4B  b"WCRP"
    ver    1B  0x01
    salt  16B  随机
    ct     N   ���文（HMAC-SHA256 计数器模式异或）
    tag   32B  HMAC-SHA256(key, ct)

密钥：
    key = PBKDF2-HMAC-SHA256(master, salt || corp_id, 200000, 32)
"""

import hashlib
import hmac
import json
import os

MAGIC = b"WCRP"
VER = 1
SALT_LEN = 16
TAG_LEN = 32
ITER = 200000

# 主密钥分片存放，避免明文成串（仅为提高阅读成本，非安全边界）
_M = ("8f3a1c9e", "4d7b2e5a", "6c1f0d83", "b9e47a25",
      "2f8c6d10", "e5b93c47", "7a2d8f61", "0c4e9b38")
_MASTER = "".join(_M).encode()


def derive_key(salt: bytes, corp_id: str) -> bytes:
    if not corp_id:
        raise ValueError("缺少 corp_id，无法派生密钥")
    return hashlib.pbkdf2_hmac(
        "sha256", _MASTER, salt + corp_id.encode("utf-8"), ITER, 32
    )


def _keystream(key: bytes, n: int) -> bytes:
    """HMAC-SHA256 计数器模式，生成 n 字节密钥流。"""
    out = bytearray()
    i = 0
    while len(out) < n:
        out += hmac.new(key, i.to_bytes(8, "big"), hashlib.sha256).digest()
        i += 1
    return bytes(out[:n])


def _xor(data: bytes, stream: bytes) -> bytes:
    return bytes(a ^ b for a, b in zip(data, stream))


def pack(plaintext: bytes, corp_id: str) -> bytes:
    salt = os.urandom(SALT_LEN)
    key = derive_key(salt, corp_id)
    ct = _xor(plaintext, _keystream(key, len(plaintext)))
    tag = hmac.new(key, ct, hashlib.sha256).digest()
    return MAGIC + bytes([VER]) + salt + ct + tag


def unpack(blob: bytes, corp_id: str) -> bytes:
    if len(blob) < 5 + SALT_LEN + TAG_LEN:
        raise ValueError("规则包损坏：长度不足")
    if blob[:4] != MAGIC:
        raise ValueError("不是规则包文件（开头标识不对）")
    ver = blob[4]
    if ver != VER:
        raise ValueError(f"规则包版本不支持：{ver}，请升级工具")
    salt = blob[5:5 + SALT_LEN]
    ct = blob[5 + SALT_LEN:-TAG_LEN]
    tag = blob[-TAG_LEN:]
    key = derive_key(salt, corp_id)
    want = hmac.new(key, ct, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, want):
        raise PermissionError(
            "规则包校验失败：不是给当前企业授权的，或文件被篡改。\n"
            "（规则包绑定企业 ID，换一个企业账号无法使用）"
        )
    return _xor(ct, _keystream(key, len(ct)))


def pack_json(obj, corp_id: str) -> bytes:
    return pack(
        json.dumps(obj, ensure_ascii=False, sort_keys=True).encode("utf-8"), corp_id
    )


def unpack_json(blob: bytes, corp_id: str):
    return json.loads(unpack(blob, corp_id).decode("utf-8"))


def load_rules(path: str, corp_id: str):
    """读规则文件：.pack 自动解密，.json 直接读（作者本机调试用）。"""
    with open(path, "rb") as f:
        blob = f.read()
    if blob[:4] == MAGIC:
        return unpack_json(blob, corp_id)
    return json.loads(blob.decode("utf-8-sig"))


def save_pack(obj, path: str, corp_id: str):
    with open(path, "wb") as f:
        f.write(pack_json(obj, corp_id))
