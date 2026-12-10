#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
握手变体 H —— 依据 1210.txt（变体 G 实车日志）取证 + 突破「视频已回连=false」超时。

现场证据（logs/1210.txt，07:17:08–07:18:16，4 轮完全一致）：
  变体 G 全链路成功：MFi 自检 / iAP2 0xAA→0x1D→0x43 / Pair-Setup→PairVerify→auth-setup /
  RTSP SETUP+RECORD / iPhone→App 视频帧解码（首关键帧 avc1.64001F），全部命中。
  唯一卡点（超时原文）：
    仪表未完成媒体协商（身份已回应=true，媒体已配置=true，收到开流请求=true，视频已回连=false）
  逐帧看：车机把【全部协商】压在 10922 控制通道（身份 0x10010 / 链路测速 0x10690 /
  蓝牙交接 0x10400 / SOCKS 0x104a0 / 命令表 0x10470 / 开流 0x10610），
  从不回连媒体口 10711 或视频口 10710/10810，也不发 dataNext(114) 拉帧。
  而 App 的 video socket 只在媒体口收到 dataStart(112)/dataNext(114) 时才登记
  （pandaMiniAdoptVideoSocket），媒体口没连 → video 永远 nil → 20s 超时。

根因结论：车机想把画面当成「控制通道上的主动推送流」，而我方仍在等它回连一个它
根本不会回连的独立视频口。iPhone→App 的 CarPlay 画面其实已经成功进来，只差把它
写到车机已经建立的那条 10922 控制连接上。

本变体做四件事（全部 variant==.pandaMini 专属，失败只告警、不影响基础构建）：
  H1. 完整落盘 0x10470 命令表：83784 字节 JSON 全文写入
      Documents/Diagnostics/cmds-10470.json（pandaMiniTrace 单行限 8192，故必须写文件），
      并分批解析 cmds 表每条命令的 FunId / 字段到 current.log，供下一轮精确适配端口与拉帧命令。
  H2. 收到 0x10470（协商最后一步）时，把当前 10922 控制 socket 登记为视频口
      （pandaMiniAdoptVideoSocket），解除 video==nil 的超时条件。
  H3. 同步预置一帧请求（pendingFrameRequests），触发输出循环经该 socket 送出首个关键帧，
      让车机在控制口就能看到画面；并用日志标注「控制口推流实验」，失败可一眼定位。
  H4. 控制通道收到 0x10610（开流）时也登记当前 socket 为视频口（双保险），
      避免车机换了命令顺序时漏登记。

用法：在应用完 panda-apply.py、变体 B/C/D/F/G 之后运行。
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
# H1. 完整落盘 0x10470 命令表 + 解析 cmds 摘要
# ----------------------------------------------------------------------
def h1_dump_cmds_table(src):
    """在 TailingProtocol 增加通用「大数据落盘」辅助（单行 trace 限 8192, 故独立文件）。"""
    anchor = '''    static func control(_ command: UInt32, identifier: UInt32 = 0, payload: Data = Data()) throws -> Data {
'''
    insertion = '''    /// 熊猫 mini：把超大控制帧载荷原样落盘为独立文件（pandaMiniTrace 单行限 8192 字节）。
    static func appendDiagnosticBlob(_ data: Data, filename: String) {
        let folder = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("Diagnostics", isDirectory: true)
        let file = folder.appendingPathComponent(filename)
        do {
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            try data.write(to: file, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
        } catch {
            appendDiagnosticSync("落盘 \\(filename) 失败：\\(error.localizedDescription)\\n")
        }
    }

'''
    if src.count(anchor) != 1:
        return src, False, src.count(anchor)
    return src.replace(anchor, insertion + anchor, 1), True, 1


# ----------------------------------------------------------------------
# H2+H3. 0x10470 case：落盘命令表 + 登记控制口为视频口 + 预置帧请求
# ----------------------------------------------------------------------
OLD_10470 = '''        case 0x10470 where variant == .pandaMini:
            // 2026-12-10 实车：车机下发的大配置帧（length≈83784）。读到即回 0x10471 空确认，
            // 保留 identifier，避免车机因收不到确认而复位整个会话。
            let head = request.payload.prefix(48).map { String(format: "%02x", $0) }.joined()
            pandaMiniTrace("\\(dashboard) ← 大配置帧 0x10470（\\(request.payload.count) 字节）载荷前48字节=\\(head)")
            try reply(socket, request, payload: Data())
            pandaMiniTrace("\\(dashboard) → 已回 0x00010471 空确认")
'''

NEW_10470 = '''        case 0x10470 where variant == .pandaMini:
            // 2026-12-11 变体 H：车机下发的 JSON 命令表（83784 字节）。
            // G 已确认这是合法大帧；H 把全文落盘并解析，供下一轮精确适配端口/拉帧命令。
            let head = request.payload.prefix(48).map { String(format: "%02x", $0) }.joined()
            pandaMiniTrace("\\(dashboard) ← 大配置帧 0x10470（\\(request.payload.count) 字节）载荷前48字节=\\(head)")
            // H1: 全文落盘（单行 trace 限 8192，故写独立文件）。
            TailingProtocol.appendDiagnosticBlob(request.payload, filename: "cmds-10470.json")
            pandaMiniTrace("\\(dashboard) 命令表已落盘 Diagnostics/cmds-10470.json（\\(request.payload.count) 字节）")
            if let object = try? TailingProtocol.object(request.payload),
               let cmds = object["cmds"] as? [[String: Any]] {
                pandaMiniTrace("\\(dashboard) 命令表 cmds 共 \\(cmds.count) 条")
                for (index, cmd) in cmds.prefix(120).enumerated() {
                    let fun = cmd["FunId"] ?? "?"
                    let keys = cmd.keys.sorted().joined(separator: ",")
                    pandaMiniTrace("\\(dashboard) cmd[\\(index)] FunId=\\(fun) keys=\\(keys)")
                }
            } else {
                pandaMiniTrace("\\(dashboard) 命令表 JSON 解析失败，已保留原始文件供离线分析")
            }
            try reply(socket, request, payload: Data())
            pandaMiniTrace("\\(dashboard) → 已回 0x00010471 空确认")
            // H2: 车机把全部协商压在 10922、从不回连独立视频口；用这条已建立的控制连接兜底当视频口。
            pandaMiniAdoptVideoSocket(socket)
            // H3: 预置一帧请求，触发输出循环经该连接送出首个关键帧（控制口推流实验）。
            condition.lock()
            pendingFrameRequests = max(pendingFrameRequests, 1)
            condition.broadcast()
            condition.unlock()
            pandaMiniTrace("\\(dashboard) ★ 控制口推流实验：已登记视频口并预置帧请求")
'''


def h2_ack_and_adopt(src):
    return sub_once(src, OLD_10470, NEW_10470, "H2/H3")


# ----------------------------------------------------------------------
# H4. 0x10610（开流）也登记当前 socket 为视频口（双保险）
#     0x10610 在控制通道走 default → pandaMiniControlFallback，
#     故在 fallback 入口识别它并登记当前连接。
# ----------------------------------------------------------------------
def h4_fallback_adopt(src):
    old = '''    private func pandaMiniControlFallback(_ socket: TailingSocket, _ request: TailingProtocol.Control) throws {
        let body = request.payload
'''
    new = '''    private func pandaMiniControlFallback(_ socket: TailingSocket, _ request: TailingProtocol.Control) throws {
        // 2026-12-11 变体 H4：0x10610（开流）在控制口到达时，把该连接登记为视频口（双保险）。
        if request.command == 0x10610 {
            pandaMiniAdoptVideoSocket(socket)
            pandaMiniTrace("\\(dashboard) ★ 开流 0x10610 到达控制口，已登记该连接为视频口")
        }
        let body = request.payload
'''
    return sub_once(src, old, new, "H4")


def main():
    ok = True
    for path, steps in [
        (TP, [("H1 大数据落盘辅助", h1_dump_cmds_table)]),
        (PXC, [("H2/H3 0x10470 落盘+登记视频口+预置帧", h2_ack_and_adopt),
               ("H4 开流登记视频口(双保险)", h4_fallback_adopt)]),
    ]:
        if not os.path.exists(path):
            print("::warning::变体 H 跳过：找不到 %s" % path)
            ok = False
            continue
        with open(path, "r", encoding="utf-8") as handle:
            src = handle.read()
        applied = 0
        for name, step in steps:
            src, hit, count = step(src)
            if hit:
                applied += 1
                print("::notice::变体 H 已应用：%s" % name)
            else:
                ok = False
                print("::warning::变体 H 跳过：%s（命中 %d 次）" % (name, count))
        if applied:
            with open(path, "w", encoding="utf-8", newline="") as handle:
                handle.write(src)
    if not ok:
        print("::warning::变体 H 有步骤未命中，请检查上面的提示")
    return 0


if __name__ == "__main__":
    sys.exit(main())
