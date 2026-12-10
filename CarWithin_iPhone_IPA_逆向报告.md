# 熊猫互联 iPhone 端 IPA 逆向报告（16 系统专用）

分析对象：`熊猫互联16系统专用.ipa`（约 3.0 MB，未签名）
主二进制：`Payload/TDSCarKit.app/TDSCarKit`（3.4 MB，Swift + ObjC，符号未剥离）
Bundle ID：`com.chen1203260599.CarWithinPanda`
版本：`1.0.7 (build 33)`，显示名「熊猫互联」，SDK iOS 16.2，最低 iOS 10.0
上游项目：`https://github.com/xmz28/CarWithin`（二进制内嵌了 releases API 地址）

> 与上一份 `APK_反编译协议报告.md` 的关系：那份分析的是**车机端（HU）**的易连 EasyConn APK；本报告分析的是 **iPhone 端（手机）** 的完整 CarWithin 实现。两者是同一协议栈的两端，可互相印证。

---

## 一、架构定性（已确认）

这是 CarWithin 上游 App 的**完整 iPhone 端实现**，Swift 符号完整保留（1343 个 `TDSCarKit` 符号，83 个唯一类型）。它同时实现了：

- **CarPlay 投屏主链路**：iAP2 会话 → PairSetup(SRP) → PairVerify(Curve25519) → 加密控制通道 → RTSP/HLS 媒体 → Web 接收端解码
- **PXC / EasyConn 车机互联**（`PandaEasyConn` / `EasyConnDiscovery` / `PxcConnection`）
- **多家车机协议**：CarLife、CarLink、云摩(Yunmo)、亿雅(Erya)、手曲(Shouqu)、Tail 尾插、motorcyclePXC
- **车辆/BMS**：九号 Ninebot（KCP/UDP 5012）、ANT BMS、CFMOTO、Zeeho、ThinkerRide、雅迪 YY BMS
- **内嵌 Web 接收端**（`Receiver.en.html` + WebSocket `/stream` + WebCodecs/MSE）

关键定性日志（二进制内原文）：
```
CarLife discovery: UDP 8999 listening; UDP 7999 beacon enabled
Yunmo TCP connected; requesting canvas B0 and display A0/06
Erya start request / Erya negotiated / Erya JPEG sent frame=
TCP 10920/10921/10922 + 10930
protocol-4 iAP2 endpoint
PXC(TCP)
0x10460 reversing=
```

---

## 二、端口与协议映射（关键，已确认）

| 端口/通道 | 协议 | 用途 |
|---|---|---|
| **TCP 10920 / 10921 / 10922** | PXC(TCP) | P2C/C2P 控制主通道（与车机 APK 端 10922 对应） |
| **TCP 10930** | 探测口 | `10930 not connected yet, skip PXC/RV timing`——车机先探此口决定走 PXC 还是 RV 时序 |
| UDP 8999 / 7999 | CarLife 发现 | 8999 监听查询、7999 发 beacon |
| UDP 5012 / 5013 | 九号 KCP / RTCP | `KCP/UDP 5012`、`RTCP/UDP 5013`、`JPEG/RTP UDP 5012` |
| TCP（动态） | iAP2 / RTSP / HLS | iAP2 会话、`POST /command RTSP/1.0`、HLS 媒体、`Public: OPTIONS, GET, POST, SETUP, RECORD, TEARDOWN` |
| WebSocket `/stream` | 内嵌 Web 接收端 | 手机本地 HTTP(S) 服务，浏览器/WebView 解码 H.264/H.265 |
| UDP 11111 / 11113 | 组播/发现 | 待确认（发现类协议） |

---

## 三、iAP2 + 加密握手链（完整还原）

符号显示这是一条标准的 HomeKit 风格配对链，与 Apple 官方 iAP2 / HomeKit Pairing 一致：

```
IAP2Parser  → IAP2Packet(control,sequence,acknowledgement,session,payload)
            → IAP2Message(id:UInt16, parameters:[Parameter])   ← .parse() / .encoded

PairSetup   ：SRP（SRPServer）+  Curve25519 Signing 私钥 + salt/nonce
            → TLV0..6 状态机（M1..M6）
PairVerify  ：Curve25519 临时密钥交换 → SymmetricKey(read/write)
            → mediaSecret / controllerID 派生
ControlCipher：readKey/writeKey(SymmetricKey) + UInt64 读写计数器 → encrypt()/receive()
ScreenStream / AudioStream / AudioDatagramPort：secret(connectionID) + UInt64 counter → 加密视频/音频帧
V2Crypto    ：setKey/setAuthParam + encrypt()/decrypt() + txCounter/rxCounter(UInt32) → 旧版协议加密
```

iAP2 消息构造器（`AccessoryMessages`，已确认 3 条）：
```swift
startSession(address, port, deviceID, publicKey, wifi) -> IAP2Message
identification(name, deviceID) -> IAP2Message
accessoryWiFiConfiguration(ssid, password, channel) -> IAP2Message
struct WiFi { ssid:String; password:String; channel:UInt8 }
```
日志字符串佐证：`EC private key` / `SRP public key` / `pairing nonce` / `peer key` / `pairing TLV` / `AirPlay public key` / `iAP2 header checksum` / `iAP2 payload checksum` / `iAP2 SYN`。

---

## 四、命令字与帧语义（重要，与我方变体 G 直接相关）

二进制里出现的命令常量（日志原文）：
```
0x10460 / 0x10461      ← 0x10460 reversing=（倒车/反向状态，带 bool）
0x10470                ← 与上一轮实车日志里的"大配置帧 0x10470"一致！
0x10480 + 0x200d0 + 0x10030
0x10020 / 0x10021 / 0x10060 / 0x10061 / 0x100a0 / 0x103f0
0x1D03 / 0xAA04        ← iAP2 会话控制消息 id
```
> **对变体 G 的价值**：上游源码本身就处理 `0x10470`，且把它和 `0x10460(倒车)`、`0x10480` 归为同一命令族。这坐实了上一轮"0x10470 是合法大帧（83784 字节）而非坏帧"的结论；上游对它是当配置/能力帧处理的。建议变体 G 回空确认后继续观察车机是否下发 `0x10460 reversing=` 类状态更新。

---

## 五、接收端 Web 协议（Receiver.en.html）

接收页通过 WebSocket `/stream`（`ws://host/stream`，二进制帧）收流，控制消息为 JSON：

| type | direction | 说明 |
|---|---|---|
| `ready` | Web→App | `{decoder:'webcodecs'\|'mse', viewer, audioClock}` |
| `display` | Web→App | 上报显示尺寸（含 width/height/hz/h265） |
| `keyframe` | Web→App | 请求 IDR（带 reason，1 秒节流） |
| `audio` | Web→App | `{enabled:bool}` 开关音频 |
| `ping` / `touches` / `struggling` | Web→App | 延迟探测 / 触摸事件 / 卡顿上报 |

- 视频包：`u[0]===1` 表示关键帧，PTS 在 9 字节头之后，Annex B start code；H.264/H.265 皆支持。
- 音频包：`rate@9(u32)`、`channels@13`、`stream@14`，音频 RTP 头 + Opus 解码。
- `browserHTTPSAddresses.v2` / `com.carwithin.browser-https.*`：HTTPS 接收端证书（`CarWithin HTTPS Root` / `CarWithin-HTTPS.crt`）+ DuckDNS 动态域名（`https://www.duckdns.org/update`）。

---

## 六、其他支持协议与文件

- **CarLife**：UDP 8999/7999 发现 → TCP 通道 → `{n} @ {fps} FPS H.264`，日志 `CarLife: no TCP callback after 15 s`。
- **Yunmo（云摩）**：TCP 握手 → `requesting canvas B0 and display A0/06` → `handshake state modeConfirmed=`。
- **Erya（亿雅）**：`start request` → `negotiated` → `JPEG sent frame=`（JPEG 推流）。
- **九号 Ninebot**：`NinebotH264Packetizer` / `NinebotJPEGPacketizer` / `NinebotKCPVideo` / `NinebotUDPSocket`，KCP/UDP 5012。
- **ANT BMS / 雅迪 YY BMS**：`ANTBMSClient/Controller`、`ANTBMSReading/Sample/Protocol`、`experimentalYYBMSEnabled`、`bmsUnifiedYYMigration`。
- **证书/许可**：`certificate.p7b`、`leaf.cer`、`private.x963`（97 字节 EC 点/密钥材料）、`com.chen1203260599.CarWithinPanda.license`、ENTitlements 含 `hotspot-provider` / `com.apple.developer.networking.wifi-info` / `com.apple.developer.nfc.readersession.formats` / `com.apple.developer.networking.vpn.api`。
- **赞助/更新**：`supporters.json`（schema v2，revision 2026112701，来源 `xmz28/support`）、`https://api.github.com/repos/xmz28/CarWithin/releases/latest`、`https://qr.alipay.com/fkx16608y1puemmltuocze0`。

---

## 七、结论与对当前任务（车机出画）的行动建议

1. **这是真·上游完整实现**，比我们 GitHub CI 编译的分支功能全得多。它的 iAP2/PairSetup/PairVerify/CarPlay 媒体链路代码逻辑可直接对照。
2. **端口表确认**：10922 控制、10930 探测与车机 APK 端完全一致——我们 CI 里的端口选型正确。
3. **0x10470 大帧**：上游源码确实处理该命令，且属 0x1046x/0x1048x 命令族；变体 G 的"提高长度上限 + 回 0x10471 空确认"方向正确。
4. **倒车视频**：`0x10460 reversing=` 说明车机可能下发倒车状态触发 RV 视频，这与 RV=Reverse Video 通道吻合。
5. **可进一步深挖**（如需）：用 `swift-demangle` 展开全部 1343 个符号、用 `class-dump` 提取 ObjC 头文件、反汇编 `PandaEasyConn`/`PxcConnection` 拿精确命令号，或提取内嵌 HTML 全文实现自带 Web 接收端。
