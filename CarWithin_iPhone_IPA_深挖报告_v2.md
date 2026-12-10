# 熊猫互联 iPhone IPA 逆向 · 深挖报告 v2

承接 `CarWithin_iPhone_IPA_逆向报告.md`，本轮用自建 Mach-O 解析器 + capstone 反汇编，把三条线挖到底：
1. 展开全部 Swift 符号（1260 个）到可读形式
2. 反汇编 iAP2 消息构造器，还原参数编码结构
3. 从二进制导出完整内嵌 Web 接收端源码并解析浏览器端协议

工具产物（均在 `nav16/`）：`macho_tools.py`（Mach-O 解析）、`demangle_swift.py`（符号展开）、`disasm_scan.py`（反汇编/立即数扫描）、`symbols_demangled.txt`（1260 个可读符号）、`receiver_embedded.html`（37197 字节完整接收端源码）。

---

## 一、Mach-O 与符号全景（已确认）

```
架构: ARM64 (cputype 0x100000c), filetype=MH_EXECUTE, 3236 个 nlist 符号
__TEXT          0x100000000  2.83 MB
__DATA_CONST    0x1002b4000  80 KB
__DATA          0x1002c8000  128 KB
__LINKEDIT      0x1002f8000  390 KB
__text          0x100006264  0x241C04 (2.37 MB)  ← 反汇编段
Swift 符号: 1260 个唯一 $s9TDSCarKit 符号
```

83 个唯一类型已全部展开到 `symbols_demangled.txt`，含每个方法/属性的虚拟地址。

---

## 二、iAP2 消息构造：参数编码结构（反汇编还原）

### 2.1 核心数据结构（从 demangled 符号确认）

```swift
struct IAP2Parameter { init(id: UInt16, value: Data); var encoded: Data }
struct IAP2Message {
    var id: UInt16
    var parameters: [IAP2Parameter]
    init(id: UInt16, parameters: [Parameter])
    static func parse(_ data: Data) -> IAP2Message
    var encoded: Data
}
struct IAP2Packet {
    var control, sequence, acknowledgement, session: UInt8
    var payload: Data
    init(control:sequence:acknowledgement:session:payload:)
    var encoded: Data
}
class IAP2Parser { func append(_ data: Data) -> [IAP2Event] }
```

### 2.2 `AccessoryMessages` 三条消息（地址 + 参数）

| 消息 | 地址 | 构造签名（demangled） |
|---|---|---|
| `identification` | `0x1001ec0d8` | `(name: String, deviceID: String) -> IAP2Message` |
| `accessoryWiFiConfiguration` | `0x1001ed36c` | `(ssid: String, password: String, channel: UInt8) -> IAP2Message` |
| `startSession` | `0x1001ed628` | `(address: String, port: UInt16, deviceID: String, publicKey: String, wifi: WiFi) -> IAP2Message` |
| `WiFi` 结构 | `0x1001ec094` | `{ ssid: String, password: String, channel: UInt8 }` |

### 2.3 参数 id 分配（反汇编 `IAP2Parameter.init` 调用点回溯）

45 处 `IAP2Parameter.init` 调用，参数 id（UInt16）按序分配：

- `identification`：参数 id = `0x0, 0x1, 0x2, 0x3, 0x4, 0x5, 0x6, 0x7, 0x8, 0x9, 0xc, 0xd`，另 `0x140`（name 字符串基址）、`0x10`（deviceID 段）
- `accessoryWiFiConfiguration`：参数 id = `0x18`(基址) 然后 `0x1`(ssid), `0x2`(password), `0x3`/`0x4`(channel)
- `startSession`：参数 id = `0x0..0x4`（address/port/deviceID/publicKey/wifi），字符串参数用 `mov w1,#0x24`/`#0x21` 指定 OPACK 编码长度（36/33 字节）

### 2.4 常量池确认的关键字符串（反汇编 adr 引用）

- `0x10027d6e0` → `"AirPlay public key"`，紧接 `"Wi-Fi name, pass..."`（配网提示）
- `0x1002c4de0` → OPACK 编码常量表（`0x8010`, `0x8037/38/39` 等 0x80xx 键码）
- `0x10024c080`/`0x10024c600` → 参数长度/偏移表（4/8/2 … 与 5/10/16/40/60/100 …）
- `0x1001ed6c8` → `mov x9,#0x12; movk x9,#0xd000,lsl#48` 构造 Swift 字符串 flag

**结论**：iAP2 参数采用 OPACK（Apple 的 TLV8 变体），每个参数 `[id:u16][len][value]`，消息 id 由各消息构造器立即可得；`startSession` 是配网核心（下发地址/端口/设备 ID/公钥/WiFi）。

---

## 三、加密链类方法全景（demangled，带地址）

```
PairSetup     0x100215498  init(identifier:signingKey:save:)  ← Curve25519.Signing.Private
              0x100215688  handle(_ data: Data)
              成员: srp(SRPServer), key(SymmetricKey), expectedState(UInt8)
PairVerify    0x10020xxxx  init(identifier:signingKey:lookup:)
              成员: mediaSecret(SymmetricKey), controllerID(String), encryptionKey/peerEphemeral/localEphemeral(Data)
ControlCipher 0x1002188a4  init(readKey:writeKey:)            ← Crypto.SymmetricKey
              0x100218bd8  encrypt(_ data: Data)
              0x1002190f8  receive(_ data: Data)
              成员: readCounter/writeCounter(UInt64), buffer(Data), failed(Bool)
ScreenStream  0x10021f398  init(secret:connectionID:)          ← SymmetricKey + UInt64
              0x10021f56c  append(_ frames: [Data])
              成员: counter(UInt64), codec(VideoCodec)
AudioStream   0x1001f1038  init(secret:connectionID:)
              0x1001f11b8  receive(_ data: Data) -> Packet
MicrophonePacketizer 0x1001f195c init(...), 0x1001f1ad0 seal(frames:)
V2Crypto      0x10022259c resetSerial / 0x100222604 startSerial / 0x100222610 setAuthParam
              setKey(_ data:Data?), encrypt(_:), decrypt(_:), txCounter/rxCounter(UInt32)
TLV8          0x100218730 encode(_ data: Data) -> [UInt8]
OPACK         0x100211ad8 encode(data: [OPACKValue]) -> Data
```

配套日志字符串（二进制内原文）：
`EC private key` / `SRP public key` / `pairing nonce` / `peer key` / `pairing TLV` / `AirPlay public key` / `iAP2 header checksum` / `iAP2 payload checksum` / `iAP2 SYN` / `protocol-4 iAP2 endpoint`

---

## 四、内嵌 Web 接收端完整协议（从 receiver_embedded.html 还原）

### 4.1 传输

- WebSocket：`ws(s)://<host>/stream`，`binaryType='arraybuffer'`
- **文本帧 = JSON 控制消息**；**二进制帧 = 视频/音频负载**
- 二进制首字节区分：`u[0]===1` 视频关键帧（IDR），`u[0]===3` 音频包，其它为视频 delta 帧

### 4.2 App → Web（JSON）

| type | 字段 | 说明 |
|---|---|---|
| `hello` | `page, perf, securePort, audio, showTouches` | 握手：页面版本校验、性能档位、HTTPS 端口、伴音开关、触摸显示 |
| `pong` | `t0, s` | 时钟同步应答：`clockOffset = s - (t0+t3)/2`（µs），取最低 RTT 样本 |
| `status` | `text` | 状态文本（仅未显示画面时） |
| `format` | `page, decoder, codec, description, width, height, fps, name, timescale, duration` | 视频格式：WebCodecs 用 `description`(base64 解码配置)，MSE 用 codec MIME |

### 4.3 Web → App（JSON）

| type | 字段 |
|---|---|
| `ready` | `decoder: 'webcodecs'\|'mse'`, `viewer`(UUID), `audioClock: bool` |
| `display` | `w, h, dpr, sw, sh, hz, h265, fullscreen, ua` |
| `keyframe` | `reason`（1 秒节流，强制 IDR） |
| `audio` | `enabled: bool` |
| `ping` | `t0`（每 1 秒，配合 pong 同步时钟） |
| `touches` | `points`（触摸事件） |
| `struggling` | `reason, count, decoder`（卡顿上报，5 次/60 秒阈值） |
| `report` | `type, text`（通用日志，截断 300 字） |

viewer ID 生成：随机 16 字节 UUID v4（byte6 置 `&15|64`，byte8 置 `&63|128`），格式化为 `xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`。

### 4.4 视频包结构（9 字节头 + 负载）

```
byte 0        : 帧类型  1=IDR关键帧, 其它=delta
byte 1..8     : PTS      u64 = getUint32(0)*2^32 + getUint32(4)  (µs)
byte 9..      : 负载     Annex B H.264/H.265 (SPS/PPS/IDR…)
```
WebCodecs 解码：`EncodedVideoChunk({type: key?'key':'delta', timestamp: ts, data: u.subarray(9)})`；硬件加速优先，低延迟优化。

### 4.5 音频包结构（15 字节头 + 负载）

```
byte 0        : 类型 = 3 (AudioPacket)
byte 1..8     : PTS (u64, µs)
byte 9..12    : rate   u32 (8000..48000)
byte 13       : channels (1..2)
byte 14       : stream id
byte 15..     : 采样帧 (2 字节/采样 × channels), frames=(len-15)/(2*channels), 1..4096
```
音频走 Web Audio API `AudioBuffer`，独立 RTP/sample 时钟（不依赖视频 PTS，因 CarPlay 静止画面时不出帧）；缓冲基线 0.18s / 上限 0.42s / 调度上限 0.55s / 积压上限 0.95s；6ms 淡入消爆音。

### 4.6 MSE 后备与自适应

- `canWebCodecs && !mse=1` → WebCodecs；否则 MediaSource（`video/mp4; codecs="<codec>"`）
- H.265 支持探测 `probeH265()`；不支持时提示改用 H.264
- 卡顿自动切换：`hitches>=5 && 距上次>60s` → 上报 struggling，必要时回退 MSE
- 首帧超时 → `report error` + 重启；解码器卡死（有缓冲但 playhead 不动）→ 跳到关键帧

### 4.7 HTTPS 接收端

`securePort>0` 时提供 `/https-setup` 链接；证书 `CarWithin HTTPS Root` / `CarWithin-HTTPS.crt`；动态域名 DuckDNS（`https://www.duckdns.org/update`）。二进制内 HTML 后紧跟 `CONTENT_ENCRYPTION` 标记 → 部分资源在 App 内加密存储。

---

## 五、对车机出画任务的进一步启示

1. **0x10470 命令族再次确认**：上游把 0x10460(reversing)/0x10470/0x10480 同族处理，且 0x10460 明确是倒车状态——车机下发大帧可能是"倒车影像配置/资源"，变体 G 回空确认后应密切看 0x10460 是否随后到达。
2. **Web 接收端可直接复用**：`receiver_embedded.html` 是一份完整的 H.264/H.265 + 音频 + 触摸接收端。若车机浏览器/WebView 可用，可绕过 Native 视频输出，直接用这套 WebSocket 协议推流。
3. **帧结构对解码有用**：如果后续需要在我方补丁里解析视频流，9 字节视频头 / 15 字节音频头已精确还原（PTS 为 µs u64）。
4. **iAP2 配网消息**：`startSession(address,port,deviceID,publicKey,wifi)` 是手机把 WiFi 凭据下发给配件的标准流程——若车机侧需要仿 iPhone 行为，这是关键消息模板。
5. **未竟方向**：`PandaEasyConn`/`PxcConnection` 是 ObjC 类（符号表无 Swift mangling），需解析 `__objc_classlist` + method list 才能提取其精确命令号；如需可继续。

---

## 附：复现命令

```bash
python macho_tools.py ipa/Payload/TDSCarKit.app/TDSCarKit "AccessoryMessage"   # 符号地址
python demangle_swift.py                                                       # 展开全部符号
python disasm_scan.py scan                                                     # 命令立即数扫描
python disasm_scan.py func 0x1001ed628 0x700                                   # 反汇编 startSession
python demangle_swift.py > symbols_demangled.txt
```
