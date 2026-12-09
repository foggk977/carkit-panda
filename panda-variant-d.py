#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
握手变体 D —— 在变体 C 基础上，依据「能出画的参照 app」的真实日志与二进制证据修正。

证据来源：
  A. 参照 app 成功日志 panda-native-redacted-diagnostics.log
     - wireless_car_capture_width=1024 / capture_height=496
     - wireless_car_probe_phone_type=iOS
     - wireless_car_pull_gated=1，request_count=114 == sent_frames=114
     - wireless_car_requested_fps=0，send_fps_milli=29974（事件驱动维持 30fps）
     - wireless_car_touch_move_rate_hz=60
     - wireless_car_encoder_target_fps=30 / bitrate_limit=12000000
  B. 参照 app 二进制 cstring
     - "10710, 10711, 10810, 10811, 10922" + "去重后最多允许 5 个候选端口。"
     - EcpCommands 表中 0x10400 与 0x10420 成对出现（请求/应答对）
     - "ECP control failed: truncated capture configuration" / "invalid capture configuration"
     - cmd32 动作表："Invalid cmd32 length" / "Unknown cmd32 action: "
     - CaptureConfig 字段：width / height / fps / orientation / touchMode / supportCodec
     - EcpFrame 字段：headerExt / payload / phoneUuid / brand / model / osVersion /
       packageName / supportH264IFrame / pubkey / encryptedHuid / bluetoothName

相对变体 C 的修正：
  D1. 采集尺寸：熊猫 mini 走 1024x496（参照 app 实测），而不是通用默认 800x384。
  D2. 0x00010400：参照实现里它与 0x00010420 成对（请求/应答对），
      因此回包走 0x00010420 而不是泛应答的 cmd+1(=0x00010401)。
  D3. 采集配置回包：以上游 CaptureConfiguration 的二进制布局为准
      （width u16LE@0 / height u16LE@2 / fps u32LE@4 / encoder u32LE@8），
      以车机下发的原始字节为模板改写这四个字段，其余未知字段原样保留。
  D4. 帧率：车机 requested_fps=0 时按参照实现取 30fps 目标，并允许车机不指定帧率。

================================================================================
【闪退修复】(2026-12-09，依据 1CarWithin-diagnostics.txt 现场日志)
--------------------------------------------------------------------------------
现象：新构建（变体 C+D）点开即闪退；旧构建（变体 B）正常，只是「仪表未完成媒体协商」超时。
现场：新构建每次都死在「车机第二次回连 10922（携带 0x00010400，82 字节）」这一刻，
      日志在 iAP2 0x1D02 之后戛然而止；而变体 B 在同一位置打印
      「控制通道未命名命令 0x00010400（82 字节）」并继续运行。

根因：变体 D 原来这行把 Int 传给了 %@——
      log(String(format: "... 采集配置 %@x%@", Command.pandaMiniCaptureAck, size.width, size.height))
      Darwin 的 printf 风格 va_list 里 %@ 期望的是 Objective-C 对象指针，
      Swift 的 CVarArg 会把 Int 原样按整数送进去，CoreFoundation 随后把它当指针
      解引用去取 description → EXC_BAD_ACCESS，进程当场死亡。
      又因为 LocalDiagnosticLog.append 是 queue.async 异步写盘，
      崩溃时队列里排队的那行「↘ 采集配置请求 …」一起丢失，
      所以现场日志里连 0x00010400 的记录都看不到。
      全量扫描确认：整条流水线里只有这两行用了 %@，其余 %@ 的实参都是字符串。

本次修复包含三点：
  F1. 这条路径上彻底不用 %@ + 标量，全部改成字符串插值 / %d / %x。
  F2. 关键步骤改成「同步落盘」取证（LocalDiagnosticLog.append 是异步的，崩溃会丢日志），
      以后再崩也能看到崩在哪一行，并顺带把 0x10400 的 82 字节原文记下来。
  F3. 处理函数不再向外抛错，避免一次异常把整条 10922 控制连接带崩。
================================================================================

用法：在应用完 panda.patch 与 panda-variant-b.py 之后，于仓库根目录运行。
每条替换都做唯一性断言；未命中只告警，不影响构建。
"""

import os
import sys

TARGET = os.path.join("App", "PxcConnection.swift")


def sub_once(src, old, new, name):
    """唯一性断言的替换。未命中返回原文并记录。"""
    count = src.count(old)
    if count != 1:
        return src, False, count
    return src.replace(old, new, 1), True, count


# ----------------------------------------------------------------------
# D1. 熊猫 mini 的采集尺寸改为 1024x496
# ----------------------------------------------------------------------
def d1_capture_default(src):
    old = "    private var negotiated = MediaSize(width: 800, height: 384, fps: 30)\n"
    new = (
        "    private var negotiated = MediaSize(width: 800, height: 384, fps: 30)\n"
        "    /// 熊猫 mini：参照能出画的实现，采集尺寸为 1024x496（wireless_car_capture_width/height）。\n"
        "    private static let pandaMiniDefaultCapture = MediaSize(width: 1024, height: 496, fps: 30)\n"
    )
    return sub_once(src, old, new, "D1a")


def d1_capture_apply(src):
    old = (
        "            condition.lock()\n"
        "            negotiated = MediaSize(width: alignedWidth, height: alignedHeight, fps: fps > 0 ? fps : 30)\n"
        "            configured = true\n"
    )
    new = (
        "            condition.lock()\n"
        "            negotiated = MediaSize(width: alignedWidth, height: alignedHeight, fps: fps > 0 ? fps : 30)\n"
        "            if variant == .pandaMini {\n"
        "                negotiated = Self.pandaMiniDefaultCapture\n"
        "                log(\"\\(dashboard) 熊猫 mini 采集尺寸固定为 \\(negotiated.width)x\\(negotiated.height)\")\n"
        "            }\n"
        "            configured = true\n"
    )
    return sub_once(src, old, new, "D1b")


# ----------------------------------------------------------------------
# D2. 0x00010400 回 0x00010420
# ----------------------------------------------------------------------
def d2_command_const(src):
    old = "        static let queryStatus: UInt32 = 0x10430\n"
    new = (
        "        static let queryStatus: UInt32 = 0x10430\n"
        "        /// 熊猫 mini：参照实现里 0x00010400 与 0x00010420 成对出现（请求/应答对），\n"
        "        /// 因此这条命令的确认走 0x00010420，而不是通用的 cmd+1。\n"
        "        static let pandaMiniCaptureRequest: UInt32 = 0x10400\n"
        "        static let pandaMiniCaptureAck: UInt32 = 0x10420\n"
    )
    return sub_once(src, old, new, "D2a")


def d2_control_case(src):
    """在 control() 的 switch 里，为 pandaMini 插入 0x00010400 的显式处理分支。"""
    old = (
        "        case Command.instrumentLog where acknowledgesInstrumentLog:\n"
    )
    new = (
        "        case Command.pandaMiniCaptureRequest where variant == .pandaMini:\n"
        "            pandaMiniCaptureRequestReply(socket, request)\n"
        "        case Command.instrumentLog where acknowledgesInstrumentLog:\n"
    )
    return sub_once(src, old, new, "D2b")


# ----------------------------------------------------------------------
# D3. 采集配置请求/应答（闪退修复后的版本）
# ----------------------------------------------------------------------
HELPER_SWIFT = r'''    /// 熊猫 mini：车机在控制通道下发 0x00010400（采集配置请求，82 字节）。
    /// 参照能出画的实现里，这条命令与 0x00010420 成对（请求/应答对），因此回包走 0x00010420。
    /// 载荷沿用上游 CaptureConfiguration 的二进制布局（width u16LE@0 / height u16LE@2 /
    /// fps u32LE@4 / encoder u32LE@8），并以车机下发的原始字节为模板改写这四个字段，
    /// 其余未知字段原样保留，避免车机解析失败后彻底静默。
    ///
    /// 绝对不要在这里用 String(format:) 的 %@ 传 Int：Darwin 的 va_list 里 %@ 期望的是
    /// Objective-C 对象指针，标量会被 CoreFoundation 当指针解引用，直接让进程崩溃。
    private func pandaMiniCaptureRequestReply(_ socket: TailingSocket, _ request: TailingProtocol.Control) {
        let body = request.payload
        let hex = body.prefix(160).map { String(format: "%02x", UInt32($0)) }.joined()
        pandaMiniTrace("\(dashboard) ↘ 采集配置请求 0x\(String(format: "%08x", request.command))（\(body.count) 字节）原始字节=\(hex)")

        let fallback = Self.pandaMiniDefaultCapture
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
        // 与上游 captureConfiguration 一致：宽高取偶数
        width = width & ~1
        height = height & ~1

        condition.lock()
        negotiated = MediaSize(width: width, height: height, fps: fps)
        configured = true
        mediaStarted = true
        condition.broadcast()
        condition.unlock()

        let payload = pandaMiniCaptureReplyPayload(request: body, width: width, height: height, fps: fps, sizeFromHead: sizeFromHead)
        do {
            try socket.write(TailingProtocol.control(Command.pandaMiniCaptureAck, identifier: request.identifier, payload: payload))
            pandaMiniTrace("\(dashboard) → 已回 0x\(String(format: "%08x", Command.pandaMiniCaptureAck)) 采集配置 \(width)×\(height)@\(fps)（\(payload.count) 字节）")
        } catch {
            pandaMiniTrace("\(dashboard) ✗ 回 0x00010420 失败：\(error.localizedDescription)")
        }
    }

    /// 采集配置应答载荷：车机下发 JSON 就回 JSON；下发二进制就以它自己的字节为模板，
    /// 只改写 width(u16LE@0)、height(u16LE@2)、fps(u32LE@4)、encoder(u32LE@8)，
    /// 其余未知字段原样保留。车机给的宽高不在合理区间时按原样回声，不去猜它的布局。
    private func pandaMiniCaptureReplyPayload(request: Data, width: Int, height: Int, fps: Int, sizeFromHead: Bool) -> Data {
        if (try? TailingProtocol.object(request)) != nil {
            if let json = try? TailingProtocol.json([
                "width": width,
                "height": height,
                "fps": fps,
                "orientation": 0,
                "touchMode": 0,
                "supportCodec": 1,
                "supportH264IFrame": true,
                "supportFunction": 0
            ]) {
                return json
            }
        }
        var payload = Data(request)
        guard payload.count >= 12 else { return payload }
        if sizeFromHead {
            payload.replaceSubrange(0..<2, with: [UInt8(width & 0xff), UInt8((width >> 8) & 0xff)])
            payload.replaceSubrange(2..<4, with: [UInt8(height & 0xff), UInt8((height >> 8) & 0xff)])
            payload.replaceSubrange(4..<8, with: [UInt8(fps & 0xff), UInt8((fps >> 8) & 0xff), UInt8((fps >> 16) & 0xff), UInt8((fps >> 24) & 0xff)])
            payload.replaceSubrange(8..<12, with: [2, 0, 0, 0])
        } else {
            // 布局未确认：只回声，不改写任何字节，避免把未知结构写坏。
            pandaMiniTrace("\(dashboard) ⚠ 采集配置载荷布局未确认，按原样回声 \(payload.count) 字节")
        }
        return payload
    }

    /// 同步落盘的关键取证日志：LocalDiagnosticLog.append 是异步写盘，
    /// 进程崩溃时队列里的内容会整段丢失，所以这条路径改用同步写。
    private func pandaMiniTrace(_ message: String) {
        let folder = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("Diagnostics", isDirectory: true)
        let file = folder.appendingPathComponent("current.log")
        let bytes = Data((message.prefix(8192) + "\n").utf8)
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


def d3_helper(src):
    """插入 pandaMiniCaptureRequestReply 与配置回包构造。"""
    anchor = "    private func travelClockReply(_ socket: TailingSocket, _ request: TailingProtocol.Control) throws {\n"
    if src.count(anchor) != 1:
        return src, False, src.count(anchor)
    return src.replace(anchor, HELPER_SWIFT + anchor, 1), True, 1


# ----------------------------------------------------------------------
# D4. 帧率：requested_fps=0 时取 30fps 目标（参照实现 send_fps_milli≈29974）
# ----------------------------------------------------------------------
def d4_fps(src):
    old = (
        "        let fallbackFPS = variant == .ns125la ? 24 : (width == 800 && height == 386 ? 25 : 30)\n"
    )
    new = (
        "        let fallbackFPS = variant == .ns125la ? 24 : (width == 800 && height == 386 ? 25 : 30)\n"
        "        // 熊猫 mini：参照实现的车机 requested_fps=0，靠事件驱动维持 30fps 目标。\n"
    )
    return sub_once(src, old, new, "D4a")


STEPS = [
    ("D1 采集尺寸常量", d1_capture_default),
    ("D1 采集尺寸应用", d1_capture_apply),
    ("D2 命令常量", d2_command_const),
    ("D2 控制通道分支", d2_control_case),
    ("D3 采集配置回包", d3_helper),
    ("D4 帧率注释", d4_fps),
]


def main():
    if not os.path.exists(TARGET):
        print("::warning::变体 D 跳过：找不到 %s" % TARGET)
        return 0

    with open(TARGET, "r", encoding="utf-8") as handle:
        src = handle.read()

    if ".pandaMini" not in src:
        print("::warning::变体 D 跳过：源码里没有 pandaMini 档位，说明补丁没打上")
        return 0

    applied = []
    skipped = []
    for name, step in STEPS:
        src, ok, count = step(src)
        if ok:
            applied.append(name)
            print("::notice::变体 D 已应用：%s" % name)
        else:
            skipped.append("%s（命中 %d 次）" % (name, count))
            print("::warning::变体 D 跳过：%s（命中 %d 次）" % (name, count))

    if not applied:
        print("::warning::变体 D 一条都没命中，未修改源码")
        return 0

    with open(TARGET, "w", encoding="utf-8", newline="") as handle:
        handle.write(src)

    print("::notice::变体 D 完成：%d 条生效，%d 条跳过" % (len(applied), len(skipped)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
