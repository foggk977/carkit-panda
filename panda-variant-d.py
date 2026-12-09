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

相对变体 C 的四处修正：
  D1. 采集尺寸：熊猫 mini 走 1024x496（参照 app 实测），而不是通用默认 800x384。
  D2. 0x00010400：参照实现里它与 0x00010420 成对（请求/应答对），
      因此回包走 0x00010420 而不是泛应答的 cmd+1(=0x00010401)。
  D3. 采集配置回包：按参照实现的 CaptureConfig 字段名补齐
      width/height/fps/orientation/touchMode/supportCodec/supportH264IFrame/supportFunction。
  D4. 帧率：车机 requested_fps=0 时按参照实现取 30fps 目标，并允许车机不指定帧率。

用法：在应用完 panda.patch 与 panda-variant-b.py 之后，于仓库根目录运行。
每条替换都做唯一性断言；未命中只告警，不影响构建。
"""

import os
import re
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
        "            try pandaMiniCaptureRequestReply(socket, request)\n"
        "        case Command.instrumentLog where acknowledgesInstrumentLog:\n"
    )
    return sub_once(src, old, new, "D2b")


# ----------------------------------------------------------------------
# D3. 采集配置回包字段补齐（参照实现的 CaptureConfig 字段名）
# ----------------------------------------------------------------------
def d3_helper(src):
    """插入 pandaMiniCaptureRequestReply 与配置回包构造。"""
    anchor = "    private func travelClockReply(_ socket: TailingSocket, _ request: TailingProtocol.Control) throws {\n"
    helper = '''    /// 熊猫 mini：车机在控制通道下发 0x00010400（采集配置请求）。
    /// 参照能出画的实现里，这条命令与 0x00010420 成对（请求/应答对），
    /// 因此回包走 0x00010420；载荷按 CaptureConfig 的字段名回 JSON。
    private func pandaMiniCaptureRequestReply(_ socket: TailingSocket, _ request: TailingProtocol.Control) throws {
        let body = request.payload
        let hex = body.prefix(160).map { String(format: "%02x", $0) }.joined()
        log(String(format: "\\(dashboard) ↘ 采集配置请求 0x%08x（%d 字节）原始字节=%@",
                   request.command, body.count, hex))
        if let text = String(data: body, encoding: .utf8), !text.isEmpty {
            log("\\(dashboard) ↘ 采集配置请求文本=\\(text.prefix(400))")
        }

        // 优先用车机给的尺寸；拿不到就用参照实现的 1024x496。
        let fallback = Self.pandaMiniDefaultCapture
        let size = pandaMiniCaptureSize(from: body)
            ?? (width: fallback.width, height: fallback.height, fps: fallback.fps)
        condition.lock()
        negotiated = MediaSize(width: size.width, height: size.height, fps: size.fps)
        configured = true
        mediaStarted = true
        condition.broadcast()
        condition.unlock()

        let payload = try TailingProtocol.json([
            "width": size.width,
            "height": size.height,
            "fps": size.fps,
            "orientation": 0,
            "touchMode": 0,
            "supportCodec": 1,
            "supportH264IFrame": true,
            "supportFunction": 0
        ])
        try socket.write(TailingProtocol.control(Command.pandaMiniCaptureAck, identifier: request.identifier, payload: payload))
        log(String(format: "\\(dashboard) → 已回 0x%08x 采集配置 %@x%@",
                   Command.pandaMiniCaptureAck, size.width, size.height))
    }

'''
    if src.count(anchor) != 1:
        return src, False, src.count(anchor)
    return src.replace(anchor, helper + anchor, 1), True, 1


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
