#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
熊猫 mini 档位 —— 语义化应用脚本（替代 panda.patch 的 git apply 方式）。

为什么不用 git apply：
    上游 xmz28/CarWithin 持续更新，git apply 依赖「上下文块完全一致」，
    上游只要在 hunk 附近插入一行（例如新增 case declaredProtocol = 202），
    补丁就会报 "patch does not apply"，进而让整条 Actions 流水线失败。
    本脚本改用「锚点行定位 + 行内替换 / 插入」，只依赖我们要改的那一行本身，
    对上游在其它位置的改动完全免疫。

等价的补丁改动（共 3 个参与编译的文件、15 处）：
  App/MotorcycleProfile.swift
    1. 新增 case pandaMini
    2. displayName 增加 .pandaMini: "吉利熊猫mini"
    3. width 增加 .pandaMini: return 1024
    4. height 增加 .pandaMini: return 600
    5. detail 增加熊猫 mini 说明
    6. instructions 增加熊猫 mini 引导
    7. pxcProfile 增加 pandaMini 分支
  App/PxcConnection.swift
    8. Variant 新增 case pandaMini
    9. reverseMediaPorts / skipsEasyConnDiscovery / respondsToEveryPull 纳入 pandaMini
    10. extensionFlag：pandaMini 走 nil
    11. replyEncoder：pandaMini 固定 2
  App/ReceiverViewController.swift
    12. InstrumentType 新增 case pandaMini = 63，menuOrder 纳入 .pandaMini
    13. engine 映射增加 case .pandaMini: return .pandaMini
    14. 测试图案按钮对 pandaMini 可见
    15. toggle/stop 测试图案支持 pandaMini

不在此脚本处理的文件（原补丁里的 Tools/*）：
    Tools/MotorcycleProtocolSmoke.swift / PandaProfileSmoke.swift / test_panda.sh
    都是本地冒烟脚本，不参与 Xcode 工程编译（generate_project.py 只收录
    App/ 与 Sources/），对 IPA 产物无影响，故不再维护。

用法：在仓库根目录（已 checkout 上游源码后）运行 python3 panda-apply.py
每处改动都做唯一性断言；已应用过的改动会跳过（幂等）。
"""

import os
import re
import sys

APPLIED = []
SKIPPED = []


def _read(path):
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


def _write(path, src):
    with open(path, "w", encoding="utf-8", newline="") as handle:
        handle.write(src)


def edit_once(src, name, old, new):
    """把 old 替换成 new。命中 0 次视为「已应用或上游已改」，命中 >1 次视为歧义。"""
    count = src.count(old)
    if count == 0:
        SKIPPED.append("%s（未命中，可能已应用）" % name)
        return src
    if count > 1:
        SKIPPED.append("%s（命中 %d 次，歧义，跳过）" % (name, count))
        return src
    APPLIED.append(name)
    return src.replace(old, new, 1)


def edit_regex(src, name, pattern, repl):
    """正则版锚点：上游在 case 列表里增删档位时仍能命中。
    命中 0 次视为「已应用或上游已改」，命中 >1 次视为歧义。"""
    matches = list(re.finditer(pattern, src))
    if len(matches) == 0:
        SKIPPED.append("%s（未命中，可能已应用或上游已改）" % name)
        return src
    if len(matches) > 1:
        SKIPPED.append("%s（命中 %d 次，歧义，跳过）" % (name, len(matches)))
        return src
    APPLIED.append(name)
    return re.sub(pattern, repl, src, count=1)


def edit_after(src, name, anchor, addition, occurrence=1):
    """在 anchor 所在行之后插入 addition（anchor 按行内子串匹配，需唯一）。"""
    lines = src.split("\n")
    hits = [i for i, line in enumerate(lines) if anchor in line]
    if len(hits) != occurrence:
        SKIPPED.append("%s（锚点命中 %d 次，期望 %d）" % (name, len(hits), occurrence))
        return src
    idx = hits[occurrence - 1]
    lines[idx + 1:idx + 1] = addition.rstrip("\n").split("\n")
    APPLIED.append(name)
    return "\n".join(lines)


def edit_before(src, name, anchor, addition, occurrence=1):
    """在 anchor 所在行之前插入 addition（anchor 按行内子串匹配，需唯一）。"""
    lines = src.split("\n")
    hits = [i for i, line in enumerate(lines) if anchor in line]
    if len(hits) != occurrence:
        SKIPPED.append("%s（锚点命中 %d 次，期望 %d）" % (name, len(hits), occurrence))
        return src
    idx = hits[occurrence - 1]
    lines[idx:idx] = addition.rstrip("\n").split("\n")
    APPLIED.append(name)
    return "\n".join(lines)


def edit_before_block(src, name, anchor_line, body_marker, addition):
    """在「anchor_line 行 + 其下一行 body_marker」构成的代码块之前插入 addition。

    比单行锚点更稳：if/for 这类行在文件里常常重复出现，配上块首行就唯一了。
    """
    lines = src.split("\n")
    hits = []
    for i in range(len(lines) - 1):
        if anchor_line in lines[i] and body_marker in lines[i + 1]:
            hits.append(i)
    if len(hits) != 1:
        SKIPPED.append("%s（块锚点命中 %d 次，期望 1）" % (name, len(hits)))
        return src
    idx = hits[0]
    lines[idx:idx] = addition.rstrip("\n").split("\n")
    APPLIED.append(name)
    return "\n".join(lines)


# ======================================================================
# App/MotorcycleProfile.swift
# ======================================================================
def apply_motorcycle_profile(path):
    if not os.path.exists(path):
        return None
    src = _read(path)

    # 1) 新增 case pandaMini
    src = edit_after(
        src, "MP1 新增 case pandaMini",
        "    case zontes150D",
        "    // 乘用车车机（亿连 EasyConn/PXC）。新增档位的稳定编号只往后追加，不复用已有 case。\n"
        "    case pandaMini",
    )

    # 2) displayName
    src = edit_once(
        src, "MP2 displayName",
        '.kove450RRHighPerf: "凯越 450RR 高性能版", .kove450RRManIsland2: "凯越 450RR 曼岛Ⅱ", .ufr150vvl: "豪爵 UFR150 VVL"]',
        '.kove450RRHighPerf: "凯越 450RR 高性能版", .kove450RRManIsland2: "凯越 450RR 曼岛Ⅱ", .ufr150vvl: "豪爵 UFR150 VVL",\n'
        '            .pandaMini: "吉利熊猫mini"]',
    )

    # 3) width
    src = edit_once(
        src, "MP3 width",
        "case .kove450Rally: return 1280; case .kove800X: return 600; case .ns150la: return 896; case .ns150gx25: return 1600; default: return 1280 }",
        "case .kove450Rally: return 1280; case .kove800X: return 600; case .ns150la: return 896; case .ns150gx25: return 1600; case .pandaMini: return 1024; default: return 1280 }",
    )

    # 4) height
    src = edit_once(
        src, "MP4 height",
        "case .kove450Rally: return 640; case .kove800X: return 1024; case .ns150la: return 768; case .ns150gx25: return 700; default: return 720 }",
        "case .kove450Rally: return 640; case .kove800X: return 1024; case .ns150la: return 768; case .ns150gx25: return 700; case .pandaMini: return 600; default: return 720 }",
    )

    # 5) detail
    src = edit_before(
        src, "MP5 detail",
        '        if self == .shouqu62 { return "H.264 · TCP 10920" }',
        '        if self == .pandaMini { return CWL("亿连 PXC · H.264 · 尺寸由车机协商 · TCP 10710/10711/10922") }\n',
    )

    # 6) instructions —— 用「if 行 + 块首行」双行锚点，定位 instructions 里的 wuyangNWG150 块
    src = edit_before_block(
        src, "MP6 instructions",
        "        if self == .wuyangNWG150 {",
        '            return CWL("停车后打开仪表手机互联页面，让 iPhone 加入 NWG150-',
        '        if self == .pandaMini {\n'
        '            return CWL("吉利熊猫 mini 乘用车车机（亿连 EasyConn/PXC 协议，实验档）。步骤：① 停车后打开车机上的手机互联/亿连页面；② 在 iPhone「设置 → 无线局域网」加入车机发出的 Wi-Fi 热点；③ 退出亿连驾驶伴侣等原厂投屏 App，避免占用 10710/10711/10922 端口；④ 先用下方「发送测试图案」按钮验证车机能否出画（此模式无需 MFi 身份），确认出画后再切回本机 CarPlay 页启动。车机 IP 留空时自动取本机网关地址（.1），探测端口 10930、控制端口 10922、视频端口 10710/10711。源画布 1024×600，实际尺寸与帧率由车机协商。为保护来源，配对身份使用本机生成的公钥/HUID，不要导入原厂身份。此档位依据 PandaPlay+ 协议静态提取与同源 PXC 实现移植，尚未通过实车出画验证，请先发送测试图案并回传脱敏诊断日志。")\n'
        '        }\n',
    )

    # 7) pxcProfile —— 用「if 行 + 块首行」双行锚点，定位 pxcProfile 里的 voge250RR 块
    src = edit_before_block(
        src, "MP7 pxcProfile",
        "        if self == .voge250RR {",
        "            return .init(width: width, height: height, fps: 30, bitrate: 4_500_000,",
        '        if self == .pandaMini {\n'
        '            // 亿连 EasyConn/PXC：控制 10922、视频 10710、媒体 10711、探测 10930（由 Variant 决定）。\n'
        '            // skipsEasyConnDiscovery 让握手直接走车机热点网关的 10930，不依赖 mDNS。\n'
        '            return .init(width: width, height: height, fps: 30, bitrate: 4_000_000,\n'
        '                         label: title, discoversEasyConn: true, pxcVariant: .pandaMini)\n'
        '        }\n',
    )

    _write(path, src)
    return src


# ======================================================================
# App/PxcConnection.swift
# ======================================================================
def apply_pxc_connection(path):
    if not os.path.exists(path):
        return None
    src = _read(path)

    # 8a) Variant 新增 case
    # 上游会往 case 列表里增删档位（如 2026-12-11 新增 nwt150Pro2025），
    # 写死整行文本会失效；这里只认「case standard, ns150la 开头的那一行」，行尾追加即可。
    src = edit_regex(
        src, "PX1 Variant 新增 case",
        r"(?m)^        case standard, ns150la, [^\n]*?(?<!, pandaMini)$",
        lambda m: m.group(0) + ", pandaMini",
    )

    # 8b) reverseMediaPorts + 注释
    src = edit_once(
        src, "PX2 reverseMediaPorts",
        "        var reverseMediaPorts: (media: UInt16, video: UInt16) { self == .zontes150D ? (10711, 10710) : (10921, 10920) }\n",
        "        /// 熊猫 mini（吉利乘用车车机，亿连 EasyConn/PXC）与升仕 150D 使用同一组 10710/10711\n"
        "        /// 反向媒体/视频端口，但控制面仍走标准 10922、探测仍走 10930。\n"
        "        var reverseMediaPorts: (media: UInt16, video: UInt16) { self == .zontes150D || self == .pandaMini ? (10711, 10710) : (10921, 10920) }\n",
    )

    # 8c) skipsEasyConnDiscovery
    src = edit_once(
        src, "PX3 skipsEasyConnDiscovery",
        "        var skipsEasyConnDiscovery: Bool { self == .ns150la || self == .ns150gx25 || self == .zontes150D || self == .cfmoto800MTX }\n",
        "        var skipsEasyConnDiscovery: Bool { self == .ns150la || self == .ns150gx25 || self == .zontes150D || self == .cfmoto800MTX || self == .pandaMini }\n",
    )

    # 8d) respondsToEveryPull 由握手变体 B 负责（它是针对已打补丁源码的二次改写），
    #     这里不重复添加，避免与变体 B 的正则替换打架。

    # 9) extensionFlag：把 pandaMini 并入 requestedExtension 那一组，
    #    之后的变体 B 会把这一组整体改成 nil。
    src = edit_regex(
        src, "PX5 extensionFlag",
        r"(?m)^        case \.easyConnLegacy, \.standard, [^\n]*?(?<!, \.pandaMini): extensionFlag = requestedExtension$",
        lambda m: m.group(0).replace(
            ": extensionFlag = requestedExtension",
            ", .pandaMini: extensionFlag = requestedExtension"),
    )

    # 10) replyEncoder：把 pandaMini 并入 encoder == 0 ? 2 : encoder 那一组，
    #     之后的变体 B 会把这一组整体改成固定 2。
    src = edit_regex(
        src, "PX6 replyEncoder",
        r"(?m)^        case \.easyConnLegacy, \.standard, [^\n]*?(?<!, \.pandaMini): replyEncoder = encoder == 0 \? 2 : encoder$",
        lambda m: m.group(0).replace(
            ": replyEncoder = encoder == 0 ? 2 : encoder",
            ", .pandaMini: replyEncoder = encoder == 0 ? 2 : encoder"),
    )

    _write(path, src)
    return src


# ======================================================================
# App/ReceiverViewController.swift
# ======================================================================
def apply_receiver_view_controller(path):
    if not os.path.exists(path):
        return None
    src = _read(path)

    # 12a) InstrumentType 新增 case pandaMini = 63
    #     锚点用 "case voge250RR = 62"，它后面可能还有别的 case（上游新增过）。
    src = edit_after(
        src, "RV1 InstrumentType 新增 case",
        "        case voge250RR = 62",
        "        // 熊猫 mini（吉利乘用车车机，亿连 PXC）。新档位编号只增不改，不复用历史值。\n"
        "        case pandaMini = 63",
    )

    # 12b) menuOrder 纳入 .pandaMini
    #     menuOrder 是一整行，直接在 .ufr150vvl 之后插入 .pandaMini。
    src = edit_once(
        src, "RV2 menuOrder 插入 .pandaMini",
        ".ufr150vvl, .zxmoto820r,",
        ".ufr150vvl, .pandaMini, .zxmoto820r,",
    )

    # 13) engine 映射
    src = edit_after(
        src, "RV3 engine 映射",
        "            case .ufr150vvl: return .ufr150vvl",
        "            case .pandaMini: return .pandaMini",
    )

    # 14) 测试图案按钮可见性
    src = edit_once(
        src, "RV4 测试图案按钮可见性",
        "        vogeTestPatternButton.isHidden = outputMode != .voge250RR || modeControl.selectedSegmentIndex != 1\n",
        "        // 测试图案走 PXC/CfmotoOutput，不需要 MFi 身份。对无极 250RR 与熊猫 mini 开放，\n"
        "        // 便于在无 MFi 身份时先验证车机能否出画。\n"
        "        vogeTestPatternButton.isHidden = !(outputMode == .voge250RR || outputMode == .pandaMini)\n"
        "            || modeControl.selectedSegmentIndex != 1\n",
    )

    # 15a) toggleVogeTestPattern
    src = edit_once(
        src, "RV5 toggle 守卫",
        "        guard outputMode == .voge250RR, modeControl.selectedSegmentIndex == 1, !running, !waitingForNetwork else { return }\n",
        "        guard (outputMode == .voge250RR || outputMode == .pandaMini),\n"
        "              modeControl.selectedSegmentIndex == 1, !running, !waitingForNetwork else { return }\n",
    )

    src = edit_once(
        src, "RV5 toggle 文案",
        '            updateMotorcycleStatus(CWL("请先加入仪表 Wi-Fi，再发送测试图案。"))\n',
        '            updateMotorcycleStatus(CWL("请先加入车机/仪表 Wi-Fi，再发送测试图案。"))\n',
    )

    src = edit_once(
        src, "RV5 toggle 变量",
        "        let addressOverride = (motorcycleAddressField.text ?? \"\").trimmingCharacters(in: .whitespacesAndNewlines)\n",
        "        let isPanda = outputMode == .pandaMini\n"
        "        let label = isPanda ? \"吉利熊猫mini\" : \"无极 250RR\"\n"
        "        let profile = (isPanda ? MotorcycleProfile.pandaMini : MotorcycleProfile.voge250RR).pxcProfile\n"
        "        let addressOverride = (motorcycleAddressField.text ?? \"\").trimmingCharacters(in: .whitespacesAndNewlines)\n",
    )

    src = edit_once(
        src, "RV5 toggle 日志",
        '        log("无极 250RR · 开始 PXC 测试图案 · Wi-Fi IP \\(address)")\n',
        '        log("\\(label) · 开始 PXC 测试图案（无需 MFi 身份）· Wi-Fi IP \\(address)")\n',
    )

    src = edit_once(
        src, "RV5 toggle profile",
        "            phone: instrumentPhoneInfo(), profile: MotorcycleProfile.voge250RR.pxcProfile,\n",
        "            phone: instrumentPhoneInfo(), profile: profile,\n",
    )

    # 15b) stopVogeTestPattern
    src = edit_after(
        src, "RV6 stop 日志",
        "        guard vogeTestSessionID != nil else { return }",
        "        let label = outputMode == .pandaMini ? \"吉利熊猫mini\" : \"无极 250RR\"",
    )

    src = edit_once(
        src, "RV6 stop 日志文本",
        '        log("无极 250RR · 已停止测试图案")\n',
        '        log("\\(label) · 已停止测试图案")\n',
    )

    _write(path, src)
    return src


def main():
    targets = [
        ("App/MotorcycleProfile.swift", apply_motorcycle_profile),
        ("App/PxcConnection.swift", apply_pxc_connection),
        ("App/ReceiverViewController.swift", apply_receiver_view_controller),
    ]

    missing = []
    for path, _ in targets:
        if not os.path.exists(path):
            missing.append(path)

    if missing:
        for path in missing:
            print("::warning::熊猫档位脚本跳过：找不到 %s" % path)
        if len(missing) == len(targets):
            print("::warning::熊猫档位脚本全部文件缺失，未做任何修改")
            return 0

    for path, func in targets:
        if os.path.exists(path):
            func(path)

    print("::notice::熊猫档位脚本：%d 处生效，%d 处跳过" % (len(APPLIED), len(SKIPPED)))
    for name in APPLIED:
        print("::notice::  ✓ %s" % name)
    for name in SKIPPED:
        print("::warning::  ⚠ %s" % name)

    # 关键能力自检：确保 pandaMini 档位真的落到位了
    checks = {
        "App/MotorcycleProfile.swift": ["case pandaMini", ".pandaMini: \"吉利熊猫mini\"", "pxcVariant: .pandaMini"],
        "App/PxcConnection.swift": [", pandaMini", ".pandaMini: extensionFlag = requestedExtension", ".pandaMini: replyEncoder = encoder == 0 ? 2 : encoder"],
        "App/ReceiverViewController.swift": ["case pandaMini = 63", ".pandaMini, .zxmoto820r", "case .pandaMini: return .pandaMini"],
    }
    missing_checks = []
    for path, needles in checks.items():
        if not os.path.exists(path):
            continue
        content = _read(path)
        for needle in needles:
            if needle not in content:
                missing_checks.append("%s 缺少 %r" % (path, needle))

    if missing_checks:
        for item in missing_checks:
            print("::error::%s" % item)
        return 1

    print("::notice::熊猫档位自检通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
