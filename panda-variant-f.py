#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
握手变体 F —— 依据第 2 份实车日志修正命令语义，并抓取"坏帧"原文。

现场证据（2CarWithin-diagnostics.txt，20:51–20:53 段）：
  ✅ 闪退已消失：变体 D 的修复生效，App 连续重连 8 轮没有崩，同步取证日志稳定输出。
  🔍 0x00010400 的 82 字节原文解出来是：
       { "address" : "30:4A:C4:4B:6F:58", "name" : "GEELY_BT", "pin" : "0000" }
     → 这是车机下发的**蓝牙配对信息**，根本不是采集配置！
     变体 D 回 128 字节采集配置 JSON 属于答非所问。
  🔍 0x000104a0（443 字节）是 SOCKS uplink offer：
       { "ctrlPort" : 11026, "dataPort" : 11025, "pwd" : "..." }
     上游 PxcCmd.swift 明确注释 "{ctrlPort,dataPort,userName,pwd} (not required)"
     → 不需要连接这两个端口，应回空确认 0x104a1（上游与参照实现都是空确认）。
  ❌ 每轮在 0x10400 或 0x104a0 之后都收到一个无法解析的帧：
       "控制帧长度或异或校验错误" → TCP10922 链路中断 → 重试循环。
     参照 app 统计 receiver_bluetooth_handoff_response_written_count=0，
     且 native_protocol_zero_named_unknown=true（未知命令静默忽略）。

本变体做四件事：
  F1. 0x10400：识别到蓝牙交接信息 → 回 0x10420 **空确认**；真识别到采集配置才回配置。
  F2. 0x104a0：pandaMini 显式回 0x104a1 **空确认**，并记录 ctrlPort/dataPort（不记 pwd）。
  F3. TailingProtocol.readControl 校验失败时**同步落盘**原始 16 字节 hex + ASCII 预览，
      下一轮就能知道那个坏帧到底是什么格式（控制头/辅助头/纯文本/加密）。
  F4. control() 入口同步记录每条入站控制命令 + identifier，下一轮可看到完整握手序列。

用法：在应用完 panda-apply.py、变体 B/C/D 之后，于仓库根目录运行。
每条替换都做唯一性断言；未命中只告警，不影响构建。
"""

import os
import sys

PXC = os.path.join("App", "PxcConnection.swift")
TP = os.path.join("App", "TailingProtocol.swift")


def sub_once(src, old, new, name):
    count = src.count(old)
    if count != 1:
        return src, False, count
    return src.replace(old, new, 1), True, count


# ----------------------------------------------------------------------
# F1. 0x10400 是蓝牙交接信息，不是采集配置
# ----------------------------------------------------------------------
def f1_size_detection(src):
    old = '''        let fallback = Self.pandaMiniDefaultCapture
        var width = fallback.width
        var height = fallback.height
        var fps = fallback.fps
        var sizeFromHead = false
        if let detected = pandaMiniCaptureSize(from: body) {
            width = detected.width
            height = detected.height
            fps = detected.fps
            sizeFromHead = true
        }
'''
    new = '''        let fallback = Self.pandaMiniDefaultCapture
        var width = fallback.width
        var height = fallback.height
        var fps = fallback.fps
        var sizeFromHead = false
        // 2026-12-09 实车证据：0x10400 的 82 字节其实是蓝牙配对信息
        // { "address": "...", "name": "GEELY_BT", "pin": "0000" }，并不是采集配置。
        // 这种情况回空确认，不要塞采集配置 JSON（答非所问会让车机走异常分支）。
        let isBluetoothHandoff = (try? TailingProtocol.object(body)).map { object in
            object["address"] != nil || object["name"] != nil || object["pin"] != nil
        } ?? false
        if isBluetoothHandoff {
            pandaMiniTrace("\\(dashboard) ↘ 识别为蓝牙交接信息（非采集配置），回空确认")
        }
        if !isBluetoothHandoff, let detected = pandaMiniCaptureSize(from: body) {
            width = detected.width
            height = detected.height
            fps = detected.fps
            sizeFromHead = true
        }
'''
    return sub_once(src, old, new, "F1a")


def f1_empty_reply(src):
    old = '''        let payload = pandaMiniCaptureReplyPayload(request: body, width: width, height: height, fps: fps, sizeFromHead: sizeFromHead)
        do {
            try socket.write(TailingProtocol.control(Command.pandaMiniCaptureAck, identifier: request.identifier, payload: payload))
            pandaMiniTrace("\\(dashboard) → 已回 0x\\(String(format: "%08x", Command.pandaMiniCaptureAck)) 采集配置 \\(width)×\\(height)@\\(fps)（\\(payload.count) 字节）")
'''
    new = '''        let payload = isBluetoothHandoff ? Data()
            : pandaMiniCaptureReplyPayload(request: body, width: width, height: height, fps: fps, sizeFromHead: sizeFromHead)
        let detail = isBluetoothHandoff ? "空确认" : "采集配置 \\(width)×\\(height)@\\(fps)"
        do {
            try socket.write(TailingProtocol.control(Command.pandaMiniCaptureAck, identifier: request.identifier, payload: payload))
            pandaMiniTrace("\\(dashboard) → 已回 0x\\(String(format: "%08x", Command.pandaMiniCaptureAck)) \\(detail)（\\(payload.count) 字节）")
'''
    return sub_once(src, old, new, "F1b")


# ----------------------------------------------------------------------
# F2. 0x104a0 SOCKS uplink offer → 空确认
# ----------------------------------------------------------------------
def f2_socks_ack(src):
    anchor = "        case Command.instrumentLog where acknowledgesInstrumentLog:\n"
    insertion = '''        case 0x104a0 where variant == .pandaMini:
            // 2026-12-09 实车证据：这是 SOCKS uplink offer {ctrlPort,dataPort,pwd}，
            // 上游 PxcCmd.swift 标注 not required，不需要真的去连这两个端口。
            // 上游与能出画的参照实现都是回空确认，而不是带 JSON 载荷的应答。
            if let object = try? TailingProtocol.object(request.payload) {
                let ctrl = object["ctrlPort"] ?? "?"
                let data = object["dataPort"] ?? "?"
                pandaMiniTrace("\\(dashboard) 收到 SOCKS 端口提议 ctrl=\\(ctrl) data=\\(data)（不需要连接）")
            }
            try reply(socket, request, payload: Data())
            pandaMiniTrace("\\(dashboard) → 已回 0x000104a1 空确认")
'''
    if src.count(anchor) != 1:
        return src, False, src.count(anchor)
    return src.replace(anchor, insertion + anchor, 1), True, 1


# ----------------------------------------------------------------------
# F3. control() 入口记录所有入站命令
# ----------------------------------------------------------------------
def f4_trace_commands(src):
    old = '''    private func control(_ socket: TailingSocket, _ request: TailingProtocol.Control) throws {
        switch request.command {
'''
    new = '''    private func control(_ socket: TailingSocket, _ request: TailingProtocol.Control) throws {
        pandaMiniTrace("\\(dashboard) ← 控制命令 0x\\(String(format: "%08x", request.command))（\\(request.payload.count) 字节，id=\\(request.identifier)）")
        switch request.command {
'''
    return sub_once(src, old, new, "F4")


# ----------------------------------------------------------------------
# F3(实现). readControl 校验失败时同步落盘坏帧原文
# ----------------------------------------------------------------------
def f3_bad_frame_dump(src):
    """F3. readControl 校验失败时同步落盘原始 16 字节头。

    上游 2026-12-11（PR #312）把 readControl 的长度上限参数化成
    `maximumLength`，guard 从 `(16...65_536).contains(length)` 改成
    `(16...Int(maximumLength)).contains(length)`，整段 guard 文本不再稳定。

    这里不再锚定 guard 行，改锚定 guard 失败分支里那一行
    `throw TailingError.protocolFailure(CWL("控制帧长度或异或校验错误"))`
    —— 它在新旧两种上游形态下都恰好出现一次，且位于 guard 的 else 分支内，
    取证代码插在它前面即可，变量 head/command/length 都在作用域内。
    """
    old = '''            throw TailingError.protocolFailure(CWL("控制帧长度或异或校验错误"))
'''
    new = '''            // 熊猫 mini 联调取证：把无法解析的控制头同步落盘，断链也不会随异步队列丢失。
            let hex = head.map { String(format: "%02x", UInt32($0)) }.joined()
            let ascii = String(data: head, encoding: .utf8)?.prefix(40) ?? ""
            let line = "控制帧异常头 hex=\\(hex) ascii=\\(ascii)\\n"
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
            throw TailingError.protocolFailure(CWL("控制帧长度或异或校验错误"))
'''
    return sub_once(src, old, new, "F3")


def main():
    ok = True
    for path, steps in [
        (PXC, [("F1 蓝牙交接识别", f1_size_detection),
               ("F1 空确认回包", f1_empty_reply),
               ("F2 SOCKS 空确认", f2_socks_ack),
               ("F4 入站命令取证", f4_trace_commands)]),
        (TP, [("F3 坏帧原文取证", f3_bad_frame_dump)]),
    ]:
        if not os.path.exists(path):
            print("::warning::变体 F 跳过：找不到 %s" % path)
            ok = False
            continue
        with open(path, "r", encoding="utf-8") as handle:
            src = handle.read()
        applied = 0
        for name, step in steps:
            src, hit, count = step(src)
            if hit:
                applied += 1
                print("::notice::变体 F 已应用：%s" % name)
            else:
                ok = False
                print("::warning::变体 F 跳过：%s（命中 %d 次）" % (name, count))
        if applied:
            with open(path, "w", encoding="utf-8", newline="") as handle:
                handle.write(src)
    if not ok:
        print("::warning::变体 F 有步骤未命中，请检查上面的提示")
    return 0


if __name__ == "__main__":
    sys.exit(main())
