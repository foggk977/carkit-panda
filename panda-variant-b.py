#!/usr/bin/env python3
"""熊猫 mini 车机握手变体 B。

把 pandaMini 的控制面参数对齐到「升仕 150D」档位——它是上游唯一实车验证过、
且与熊猫 mini 使用同一组反向端口(10710 视频 / 10711 媒体)的档位。

改动四条：
1. respondsToEveryPull += pandaMini
   车机主动关闭/重开视频连接时，不再判定为整个会话失败（原来会直接断掉会话）。
2. extensionFlag = nil
   不再把车机请求的扩展位原样回传。
3. replyEncoder = 2
   固定回包编码器，不再回声车机下发的值。
4. 探测帧 phoneType = .iOS
   乘用车车机按 iPhone 客户端流程握手，原版声明的是 .android。

逐条精确替换；任何一条没命中就打印警告并继续，不让构建失败。
"""

import pathlib
import re
import sys

def edit(path, pattern, repl, desc):
    p = pathlib.Path(path)
    if not p.exists():
        print(f"::warning::变体 B 跳过：找不到 {path}")
        return False
    text = p.read_text(encoding="utf-8")
    new, n = re.subn(pattern, repl, text, count=1)
    if n == 0:
        print(f"::warning::变体 B 未命中：{desc}")
        return False
    p.write_text(new, encoding="utf-8")
    print(f"变体 B 已应用：{desc}")
    return True

ok = True

ok &= edit(
    "App/PxcConnection.swift",
    r"(var respondsToEveryPull: Bool \{[^}]*?self == \.voge250RR)( \})",
    r"\1 || self == .pandaMini\2",
    "pandaMini 对每次拉流都应答（车机重连视频口不再判定会话失败）",
)

ok &= edit(
    "App/PxcConnection.swift",
    r"(\.pandaMini: extensionFlag = )requestedExtension",
    r"\g<1>nil",
    "pandaMini 不回传扩展位",
)

ok &= edit(
    "App/PxcConnection.swift",
    r"(\.pandaMini: replyEncoder = )encoder == 0 \? 2 : encoder",
    r"\g<1>2",
    "pandaMini 固定回包编码器 2",
)

ok &= edit(
    "App/ReceiverViewController.swift",
    r"phoneType: variant == \.zontes150D \? \.iOS : \.android",
    r"phoneType: (variant == .zontes150D || variant == .pandaMini) ? .iOS : .android",
    "pandaMini 探测帧声明为 iOS 客户端",
)

print("变体 B 结果：", "全部命中" if ok else "部分未命中（未命中的项保持基础版本）")
sys.exit(0)
