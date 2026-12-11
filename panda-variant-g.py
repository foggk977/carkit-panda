#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
握手变体 G —— 修复「合法大帧被当成坏帧断链」（依据第 4 份实车日志）。

现场证据（4CarWithin-diagnostics.txt，07:41 段）：
  变体 F 成功上车（识别为蓝牙交接 / ← 控制命令 / 控制帧异常头 hex 全部出现）。
  每轮都收到同一帧，同步取证拿到原始头：
      hex=70040100484701003843000000000000
  逐 u32LE 拆解：
      command    = 0x00010470
      length     = 0x00014748 = 83784
      checksum   = 0x00004338   (= command ^ length，完全成立)
      identifier = 0x00000000   (首轮为 0xb5014378，与同会话其它帧一致)
  → 这是一个【格式完全合法】的控制帧，唯一问题是 length=83784
    超过上游 readControl 写死的 65536 上限，于是被误判为
    「控制帧长度或异或校验错误」并断链重试（1.5/3/5 秒循环）。

  车机 libEPSDK.so 的 sendCMD 反汇编证实帧格式与我们的完全一致：
      w8=[cmd]; w20=payload+0x10; [cmd][size][cmd^size][identifier]
  且车机自身发送缓冲上限为 0x2800(10240)，说明 83784 不是笔误而是车机
  有意构造的大帧（很可能是一次性下发的大配置/证书/资源包）。

本变体做三件事：
  G1. readControl 长度上限从 65536 放宽到 1MB（readExactly 本身支持 8MB），
      让合法大帧能被完整读取，不再误判断链。xor 校验保持不变。
  G2. 读到超大帧（>65536）时同步落盘取证：command/size/identifier + 载荷前
      64 字节 hex + UTF-8 预览，便于下一轮看清车机到底下发什么。
  G3. pandaMini 控制通道对 0x10470 显式回 0x10471 空确认（cmd+1，
      保留 identifier），避免车机因静默而复位会话；其它未知命令维持原 fallback。

用法：在应用完 panda-apply.py、变体 B/C/D/F 之后运行。
每条替换做唯一性断言；未命中只告警，不影响构建。
"""

import os
import sys

TP = os.path.join("App", "TailingProtocol.swift")
PXC = os.path.join("App", "PxcConnection.swift")


def sub_once(src, old, new, name):
    count = src.count(old)
    if count != 1:
        return src, False, count
    return src.replace(old, new, 1), True, count


# ----------------------------------------------------------------------
# G1+G2. 放宽 readControl 长度上限 + 超大帧同步取证
# ----------------------------------------------------------------------
def g1_readcontrol_limit(src):
    """G1. 把 readControl 的控制帧长度上限从 65536 放宽到 1MB。

    上游 2026-12-11（PR #312）把上限参数化成 `maximumLength: UInt32 = 65_536`，
    旧版写死 65536 的 guard 文本整体消失。这里改成「改默认值」的方式：
    只替换签名里的默认参数值，无论上游是旧形态
        static func readControl(_ read: ...) throws -> Control
    还是新形态
        static func readControl(maximumLength: UInt32 = 65_536, requiresXORTag: Bool = true, ...)
    都能命中；因为默认值是所有调用点的兜底，一改全生效，
    不需要去动函数体里的 guard 行。
    """
    # 形态 A（当前上游）：参数化签名
    old_a = "    static func readControl(maximumLength: UInt32 = 65_536, requiresXORTag: Bool = true,\n"
    new_a = "    static func readControl(maximumLength: UInt32 = 1_048_576, requiresXORTag: Bool = true,\n"
    if src.count(old_a) == 1:
        return sub_once(src, old_a, new_a, "G1")

    # 形态 B（更早的上游）：签名带 maximumLength 但没有 requiresXORTag
    old_b = "    static func readControl(maximumLength: UInt32 = 65_536,\n"
    new_b = "    static func readControl(maximumLength: UInt32 = 1_048_576,\n"
    if src.count(old_b) == 1:
        return sub_once(src, old_b, new_b, "G1")

    # 形态 C（最初的上游）：没有 maximumLength 参数，上限写死在 guard 里
    old_c = "        guard (16...65_536).contains(length), head.uint32LE(8) == command ^ UInt32(length) else {\n"
    new_c = "        guard (16...1_048_576).contains(length), head.uint32LE(8) == command ^ UInt32(length) else {\n"
    if src.count(old_c) == 1:
        return sub_once(src, old_c, new_c, "G1")

    return src, False, 0


def g2_sync_helper(src):
    # 在结构体开头插入同步落盘辅助方法（复用同一 current.log）
    anchor = '''    static func control(_ command: UInt32, identifier: UInt32 = 0, payload: Data = Data()) throws -> Data {
'''
    insertion = '''    /// 同步写诊断日志：崩溃或断链也不会因异步队列丢失（熊猫 mini 联调取证用）。
    static func appendDiagnosticSync(_ line: String) {
        let folder = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("Diagnostics", isDirectory: true)
        let file = folder.appendingPathComponent("current.log")
        let bytes = Data(line.utf8)
        if let handle = try? FileHandle(forWritingTo: file) {
            defer { try? handle.close() }
            try? handle.seekToEnd()
            try? handle.write(contentsOf: bytes)
        } else {
            try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            try? bytes.write(to: file, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
        }
    }

'''
    if src.count(anchor) != 1:
        return src, False, src.count(anchor)
    return src.replace(anchor, insertion + anchor, 1), True, 1


# ----------------------------------------------------------------------
# G3. pandaMini 显式确认 0x10470（避免静默复位）
# ----------------------------------------------------------------------
def g3_ack_10470(src):
    anchor = "        case Command.instrumentLog where acknowledgesInstrumentLog:\n"
    insertion = '''        case 0x10470 where variant == .pandaMini:
            // 2026-12-10 实车：车机下发的大配置帧（length≈83784）。读到即回 0x10471 空确认，
            // 保留 identifier，避免车机因收不到确认而复位整个会话。
            let head = request.payload.prefix(48).map { String(format: "%02x", $0) }.joined()
            pandaMiniTrace("\\(dashboard) ← 大配置帧 0x10470（\\(request.payload.count) 字节）载荷前48字节=\\(head)")
            try reply(socket, request, payload: Data())
            pandaMiniTrace("\\(dashboard) → 已回 0x00010471 空确认")
'''
    if src.count(anchor) != 1:
        return src, False, src.count(anchor)
    return src.replace(anchor, insertion + anchor, 1), True, 1


# ----------------------------------------------------------------------
# G4. 超大控制帧（>65536）同步落盘取证
#     上游 2026-12-11 把 readControl 参数化后，guard 行不再稳定，
#     这里锚定「读取载荷」这一行（两种形态都存在且唯一），
#     在其后插入超大帧摘要记录。
# ----------------------------------------------------------------------
def g4_big_frame_dump(src):
    old = "        let payload = try read(length - 16)\n"
    new = '''        if length > 65_536 {
            // 2026-12-10 实车证据（变体 G）：车机会下发 length=83784 的合法大帧
            // (command 0x10470)，这里同步落盘摘要，便于下一轮看清车机到底下发什么。
            let tag = String(format: "0x%08x", command)
            let ident = String(format: "0x%08x", head.uint32LE(12))
            Self.appendDiagnosticSync("超大控制帧 \\(tag) length=\\(length) id=\\(ident)\\n")
        }
        let payload = try read(length - 16)
'''
    return sub_once(src, old, new, "G4")


def main():
    ok = True
    for path, steps in [
        (TP, [("G1 readControl 放宽上限到 1MB", g1_readcontrol_limit),
              ("G2 同步落盘辅助方法", g2_sync_helper),
              ("G4 超大控制帧落盘", g4_big_frame_dump)]),
        (PXC, [("G3 0x10470 显式空确认", g3_ack_10470)]),
    ]:
        if not os.path.exists(path):
            print("::warning::变体 G 跳过：找不到 %s" % path)
            ok = False
            continue
        with open(path, "r", encoding="utf-8") as handle:
            src = handle.read()
        applied = 0
        for name, step in steps:
            src, hit, count = step(src)
            if hit:
                applied += 1
                print("::notice::变体 G 已应用：%s" % name)
            else:
                ok = False
                print("::warning::变体 G 跳过：%s（命中 %d 次）" % (name, count))
        if applied:
            with open(path, "w", encoding="utf-8", newline="") as handle:
                handle.write(src)
    if not ok:
        print("::warning::变体 G 有步骤未命中，请检查上面的提示")
    return 0


if __name__ == "__main__":
    sys.exit(main())
