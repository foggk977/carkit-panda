#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""握手变体 C —— 熊猫 mini（吉利乘用车车机 / 亿连 EasyConn-PXC）适配。

改动依据（全部来自实车诊断日志与可用工程的静态分析）：

1. 诊断日志：控制通道在身份交换、链路测速之后，车机下发 0x00010400（82 字节）。
   旧实现把它记成「控制通道未命名命令」且不回包，车机随即彻底静默；
   媒体通道 10711 与视频通道 10710 从未被回连，最终 20 秒超时「仪表未完成媒体协商」。
   同为亿连家族的 yilianTravel 在通用应答名单里，因此 pandaMini 缺失应答是最可疑的协议缺口。

2. 可用工程的默认候选端口表是 `10710, 10711, 10810, 10811, 10922`（去重后最多 5 个）。
   旧实现只监听 10922/10711/10710，缺 10811/10810 这一组反向端口。

3. 可用工程按 "ECP control" 解析 capture configuration，即采集配置直接走控制通道，
   而不是经典 PXC 的 10921 媒体通道。

因此变体 C 做五件事：

A. 多端口监听：10922（控制）+ 10711/10710 + 10811/10810，任一被回连都能接上。
   附加端口监听失败只告警不致命，控制口仍然必须成功。
B. 控制通道未命名命令自适应应答：
   - 先把载荷当 JSON / 二进制宽高识别成采集配置 → 更新画布尺寸、回 cmd+1 + JSON 采集配置；
   - 载荷是 JSON 但识别不出尺寸 → 回 cmd+1 + {"supportFunction":0}（与可用工程一致）；
   - 都不像 → 按 EasyConn 通用规则回 cmd+1 空载荷。
C. 控制通道若收到拉帧请求（命令低 16 位为 114）也排队一帧。
D. 车机把拉帧请求发到哪个连接，就把哪个连接登记成视频口，
   这样不依赖「哪组端口是媒体、哪组是视频」的猜测。
E. 超时信息带上阶段状态（身份/已配置/已开流/视频已回连），便于下一轮定位。

每条替换都做唯一性断言：命中 0 次或多次都会明确报错并跳过该条，
不会让流水线整体失败。
"""

import os
import re
import sys

TARGET = os.path.join("App", "PxcConnection.swift")

# ---------------------------------------------------------------- 替换块定义

def variant_ports(src):
    """A1. Variant 里新增多端口候选与视频口判定。"""
    match = re.search(
        r"^        var reverseMediaPorts: \(media: UInt16, video: UInt16\) \{[^\n]*\}\n",
        src, re.M)
    if match is None:
        return src, "<<NOT_FOUND>>", "<<NOT_FOUND>>"
    old = match.group(0)
    new = old + (
        "        /// 熊猫 mini 车机除了 10711/10710，还可能回连 10811（媒体）/10810（视频）这一组反向端口。\n"
        "        /// 可用工程的默认候选端口表是 10710、10711、10810、10811、10922（去重后最多 5 个）。\n"
        "        var reverseMediaPortCandidates: [(media: UInt16, video: UInt16)] {\n"
        "            self == .pandaMini\n"
        "                ? [(media: 10711, video: 10710), (media: 10811, video: 10810)]\n"
        "                : [(media: reverseMediaPorts.media, video: reverseMediaPorts.video)]\n"
        "        }\n"
        "        func isVideoPort(_ port: UInt16) -> Bool { reverseMediaPortCandidates.contains { $0.video == port } }\n"
    )
    return src, old, new


def listener_ports(src):
    """A2. start() 里监听全部候选端口；附加端口失败只告警。"""
    old = (
        "        var listeners: [(UInt16, TailingSocket)] = []\n"
        "        for port in [Port.control, variant.reverseMediaPorts.media, variant.reverseMediaPorts.video] {\n"
        "            let server = try tracked(TailingSocket.create())\n"
        "            try server.listen(localIP: localIP, port: port)\n"
        "            listeners.append((port, server))\n"
        "        }\n"
    )
    new = (
        "        var listeners: [(UInt16, TailingSocket)] = []\n"
        "        var listenPorts: [UInt16] = [Port.control]\n"
        "        for pair in variant.reverseMediaPortCandidates {\n"
        "            listenPorts.append(pair.media)\n"
        "            listenPorts.append(pair.video)\n"
        "        }\n"
        "        var actualPorts: [UInt16] = []\n"
        "        for port in listenPorts {\n"
        "            do {\n"
        "                let server = try tracked(TailingSocket.create())\n"
        "                try server.listen(localIP: localIP, port: port)\n"
        "                listeners.append((port, server))\n"
        "                actualPorts.append(port)\n"
        "            } catch {\n"
        "                if port == Port.control { throw error }\n"
        "                log(\"\\(dashboard) TCP\\(port) 监听失败，跳过该候选端口：\\(error.localizedDescription)\")\n"
        "            }\n"
        "        }\n"
    )
    return src, old, new


def listener_log(src):
    """A3. 监听日志改成打印实际监听到的端口。"""
    old = (
        '        log("\\(dashboard) TCP 已监听 \\(localIP):\\(Port.control)/'
        '\\(variant.reverseMediaPorts.media)/\\(variant.reverseMediaPorts.video)，正在探测仪表")\n'
    )
    new = (
        '        log("\\(dashboard) TCP 已监听 \\(localIP):'
        '\\(actualPorts.map { String(describing: $0) }.joined(separator: "/"))，正在探测仪表")\n'
    )
    return src, old, new


def accept_video_port(src):
    """A4. accept() 里按候选端口判定视频口。"""
    old = "                if port == variant.reverseMediaPorts.video {\n"
    new = "                if variant.isVideoPort(port) {\n"
    return src, old, new


def serve_fail_on_close(src):
    """A5. serve() 的断链判定同样按候选端口。

    上游 2026-12-11（PR #313）把 failOnClose 的第二个条件从
    `variant == .cfmoto800MTX` 改成了 `variant.sendsControlHeartbeat`，
    整行文本不再稳定。这里只锚定行首稳定的 `let failOnClose = (` 与
    `port == variant.reverseMediaPorts.video`，把端口判定换成 isVideoPort，
    行尾条件保持上游原样（两种形态都兼容）。
    """
    match = re.search(
        r"^(            let failOnClose = \()port == variant\.reverseMediaPorts\.video",
        src, re.M)
    if match is None:
        return src, "<<NOT_FOUND>>", "<<NOT_FOUND>>"
    old = match.group(0)
    new = "            let failOnClose = (variant.isVideoPort(port)"
    return src, old, new


def control_default(src):
    """B. 控制通道未命名命令交给熊猫专用自适应应答。"""
    old = (
        "        default:\n"
        "            log(String(format: \"\\(dashboard) 控制通道未命名命令 0x%08x（%d 字节）\",\n"
        "                       request.command, request.payload.count))\n"
        "            if (variant == .ns125la || variant == .ns150gx25 || variant == .qj600RS || variant == .yilianTravel || variant == .cfmoto800MTX), Self.needsGenericAck(request.command) {\n"
    )
    new = (
        "        default:\n"
        "            log(String(format: \"\\(dashboard) 控制通道未命名命令 0x%08x（%d 字节）\",\n"
        "                       request.command, request.payload.count))\n"
        "            if variant == .pandaMini {\n"
        "                try pandaMiniControlFallback(socket, request)\n"
        "                return\n"
        "            }\n"
        "            if (variant == .ns125la || variant == .ns150gx25 || variant == .qj600RS || variant == .yilianTravel || variant == .cfmoto800MTX), Self.needsGenericAck(request.command) {\n"
    )
    return src, old, new


def control_helpers(src):
    """B/C/D. 插入熊猫专用的控制通道自适应应答、采集配置识别与视频口自适应登记。"""
    old = "    private func travelClockReply(_ socket: TailingSocket, _ request: TailingProtocol.Control) throws {\n"
    new = '''    /// 熊猫 mini：车机会把采集配置之类的协商内容直接放在控制通道上
    /// （可用工程按 "ECP control" 解析 capture configuration），而且未命名命令必须拿到确认。
    /// 这里做自适应应答：先尝试把载荷识别成采集配置，识别不出就按 EasyConn 通用规则回 cmd+1。
    private func pandaMiniControlFallback(_ socket: TailingSocket, _ request: TailingProtocol.Control) throws {
        let body = request.payload
        let hex = body.prefix(120).map { String(format: "%02x", $0) }.joined()
        let tag = String(format: "0x%08x", request.command)
        log("\\(dashboard) ↘ 未命名命令 \\(tag) 原始字节=\\(hex)")
        if let text = String(data: body, encoding: .utf8), !text.isEmpty {
            log("\\(dashboard) ↘ 未命名命令 \\(tag) 文本=\\(text.prefix(400))")
        }
        // 车机有可能把拉帧请求（媒体通道的 114）也放在控制通道上。
        if request.command & 0xffff == 114 {
            condition.lock()
            pendingFrameRequests = variant.respondsToEveryPull ? pendingFrameRequests + 1 : 1
            condition.broadcast()
            condition.unlock()
            log("\\(dashboard) ↘ 控制通道收到拉帧请求，已排队一帧")
        }
        if let size = pandaMiniCaptureSize(from: body) {
            condition.lock()
            negotiated = MediaSize(width: size.width, height: size.height, fps: size.fps)
            configured = true
            mediaStarted = true
            condition.broadcast()
            condition.unlock()
            let payload = try TailingProtocol.json([
                "width": size.width,
                "height": size.height,
                "orientation": 0,
                "touchMode": 0,
                "supportCodec": 1,
                "supportH264IFrame": true,
                "supportFunction": 0
            ])
            try reply(socket, request, payload: payload)
            log("\\(dashboard) → 已回 \\(String(format: "0x%08x", request.command &+ 1)) 采集配置 \\(size.width)×\\(size.height)")
            return
        }
        if (try? TailingProtocol.object(body)) != nil {
            let payload = try TailingProtocol.json(["supportFunction": 0])
            try reply(socket, request, payload: payload)
            let summary = "{\\"supportFunction\\":0}"
            log("\\(dashboard) → 已回 \\(String(format: "0x%08x", request.command &+ 1)) \\(summary)")
            return
        }
        if Self.needsGenericAck(request.command) {
            try reply(socket, request, payload: Data())
            log("\\(dashboard) → 已回 \\(String(format: "0x%08x", request.command &+ 1))（空确认）")
        }
    }

    /// 采集配置识别：优先 JSON（width/height，允许 captureWidth 等别名），其次二进制 u16LE 宽高。
    private func pandaMiniCaptureSize(from body: Data) -> (width: Int, height: Int, fps: Int)? {
        if let object = try? TailingProtocol.object(body) {
            var flat = object
            for key in ["capture", "captureConfiguration", "config", "display"] {
                if let nested = object[key] as? [String: Any] {
                    for (name, value) in nested { flat[name] = value }
                }
            }
            func number(_ keys: [String]) -> Int? {
                for key in keys {
                    if let value = (flat[key] as? NSNumber)?.intValue { return value }
                    if let text = flat[key] as? String, let value = Int(text) { return value }
                }
                return nil
            }
            let width = number(["width", "captureWidth", "videoWidth", "w"])
            let height = number(["height", "captureHeight", "videoHeight", "h"])
            if let width = width, let height = height,
               (240...1920).contains(width), (240...1080).contains(height) {
                let fps = number(["fps", "frameRate", "refreshRate"]) ?? 30
                return (width, height, max(1, min(60, fps)))
            }
            return nil
        }
        if body.count >= 4 {
            let width = Int(body.uint16LE(0)), height = Int(body.uint16LE(2))
            if (240...1920).contains(width), (240...1080).contains(height) {
                return (width, height, 30)
            }
        }
        return nil
    }

    /// 熊猫 mini：车机把拉帧请求发到哪个连接，就把哪个连接登记成视频口，
    /// 这样就不依赖「哪一组端口是媒体、哪一组是视频」的猜测。
    private func pandaMiniAdoptVideoSocket(_ socket: TailingSocket) {
        guard variant == .pandaMini else { return }
        condition.lock()
        let changed = (video !== socket) && !closed
        if changed { video = socket; condition.broadcast() }
        condition.unlock()
        if changed { log("\\(dashboard) ↘ 已把当前连接登记为视频口") }
    }

''' + old
    return src, old, new


def media_data_start_adopt(src):
    """D. 媒体通道收到开流请求时，登记视频口。"""
    # 上游会在 `case Command.dataStart:` 与通用逻辑之间插入 voge250RR 分支，
    # 因此锚点不带 case 行，只认这唯一的三行通用逻辑（新旧源码均唯一）。
    old = (
        "            condition.lock()\n"
        "            guard configured else { condition.unlock(); throw TailingError.protocolFailure(\"仪表在媒体配置前请求开流\") }\n"
        "            condition.unlock()\n"
    )
    new = (
        "            condition.lock()\n"
        "            guard configured else { condition.unlock(); throw TailingError.protocolFailure(\"仪表在媒体配置前请求开流\") }\n"
        "            condition.unlock()\n"
        "            pandaMiniAdoptVideoSocket(socket)\n"
    )
    return src, old, new


def media_data_next_adopt(src):
    """D. 媒体通道收到逐帧拉取请求时，登记视频口。"""
    old = (
        "        case Command.dataNext:\n"
        "            condition.lock()\n"
    )
    new = (
        "        case Command.dataNext:\n"
        "            pandaMiniAdoptVideoSocket(socket)\n"
        "            condition.lock()\n"
    )
    return src, old, new


def media_default(src):
    """D2. 媒体通道未命名命令也打印原始字节。"""
    old = (
        "        default:\n"
        "            log(String(format: \"\\(dashboard) 媒体通道 TCP%d 未命名命令 %d（%d 字节）\",\n"
        "                       Int(port), Int(request.command), request.payload.count))\n"
    )
    new = (
        "        default:\n"
        "            log(String(format: \"\\(dashboard) 媒体通道 TCP%d 未命名命令 %d（%d 字节）\",\n"
        "                       Int(port), Int(request.command), request.payload.count))\n"
        "            if variant == .pandaMini {\n"
        "                let hex = request.payload.prefix(120).map { String(format: \"%02x\", $0) }.joined()\n"
        "                log(\"\\(dashboard) ↘ 媒体通道原始字节=\\(hex)\")\n"
        "            }\n"
    )
    return src, old, new


def timeout_stages(src):
    """E. 超时信息带上阶段状态。"""
    old = (
        "                throw TailingError.timeout(\"仪表未完成媒体协商，请确认仪表停在「手机互联」页面并退出官方投屏\")\n"
    )
    new = (
        "                if variant == .pandaMini {\n"
        "                    let stages = \"身份已回应=\\(huid != nil)，媒体已配置=\\(configured)，收到开流请求=\\(mediaStarted)，视频已回连=\\(video != nil)\"\n"
        "                    throw TailingError.timeout(\"仪表未完成媒体协商（\\(stages)），请确认仪表停在「手机互联」页面并退出官方投屏\")\n"
        "                }\n"
        "                throw TailingError.timeout(\"仪表未完成媒体协商，请确认仪表停在「手机互联」页面并退出官方投屏\")\n"
    )
    return src, old, new


STEPS = [
    ("A1 多端口候选", variant_ports),
    ("A2 监听全部候选端口", listener_ports),
    ("A3 监听日志", listener_log),
    ("A4 accept 视频口判定", accept_video_port),
    ("A5 serve 断链判定", serve_fail_on_close),
    ("B 控制通道自适应应答", control_default),
    ("B/C/D 熊猫应答、采集配置识别、视频口自适应", control_helpers),
    ("D 媒体通道登记视频口(开流)", media_data_start_adopt),
    ("D 媒体通道登记视频口(拉帧)", media_data_next_adopt),
    ("D1 媒体通道原始字节", media_default),
    ("E 超时阶段状态", timeout_stages),
]


def main():
    if not os.path.exists(TARGET):
        print("::error::找不到 " + TARGET + "，请确认工作目录是仓库根目录")
        sys.exit(1)

    with open(TARGET, "r", encoding="utf-8") as handle:
        src = handle.read()

    # 护栏：变体 C 的全部代码都引用 .pandaMini 这个档位。
    # 如果 panda 补丁没有打上（例如上游源码漂移导致 git apply 失败），
    # 直接放弃变体 C，避免 Swift 编译报"找不到 .pandaMini"而让整条流水线失败。
    if "pandaMini" not in src:
        print("::warning::变体 C 放弃：当前源码里没有 pandaMini 档位，"
              "说明熊猫补丁没有成功应用，保持基础版本继续编译")
        print("变体 C 完成：应用 0 项")
        return

    original = src
    applied, skipped = [], []

    for name, step in STEPS:
        src, old, new = step(src)
        if old == new:
            skipped.append("%s（上下文未命中）" % name)
            print("::warning::变体 C 跳过：%s（上下文未命中）" % name)
            continue
        count = src.count(old)
        if count != 1:
            skipped.append("%s（命中 %d 次）" % (name, count))
            print("::warning::变体 C 跳过：%s（命中 %d 次）" % (name, count))
            continue
        src = src.replace(old, new, 1)
        applied.append(name)
        print("::notice::变体 C 已应用：%s" % name)

    if src != original:
        with open(TARGET, "w", encoding="utf-8") as handle:
            handle.write(src)

    print("变体 C 完成：应用 %d 项" % len(applied))
    for item in skipped:
        print("  跳过 %s" % item)

    # 自检：关键标记必须存在。
    checks = [
        ("reverseMediaPortCandidates", 1),
        ("pandaMiniControlFallback", 1),
        ("pandaMiniCaptureSize", 1),
        ("pandaMiniAdoptVideoSocket", 1),
        ("listenPorts", 1),
        ("actualPorts", 1),
    ]
    missing = [token for token, minimum in checks if src.count(token) < minimum]
    if missing:
        print("::error::变体 C 自检失败：缺少 %s" % ", ".join(missing))
        sys.exit(1)
    print("变体 C 自检通过")


if __name__ == "__main__":
    main()
