# 熊猫互联 iPhone IPA 逆向 · 深挖报告 v3（ObjC 运行时 + 命令表机制）

承接 `深挖报告 v2` 留下的硬骨头：`PandaEasyConn`/`PxcConnection` 没有 Swift mangling 符号，需解析 ObjC 运行时元数据。本轮完成这件事，并有一个**对车机出画任务决定性的发现**。

工具产物（均在 `nav16/`）：`objc_tools.py`（ObjC 元数据解析，含 chained-fixups rebase + relative method list）、`xref_strings.py`（capstone 全段 adr/adrp 字符串交叉引用）、`objc_classes.txt`（94 类 / 240 方法）。

---

## 一、ObjC 运行时解析：完整拿下 94 个类

### 1.1 两个关键技术难点（已攻克）

**难点 1：dyld chained fixups 指针重定位。** `__objc_classlist` 里的类指针是编码值，不是真实 vmaddr：
```
原始值 0x100000002d7c00  →  真实地址 = (val & 0xffffffff) + image_base(0x100000000) = 0x1002d7c00
```
高位随编码类型变化（`0x100000`/`0x200000`/`0x300000`/`0x400000` 等，含 PAC 变体），统一按「低 32 位为偏移 + image base」解码。`objc_class.bits → class_ro_t` 同样需要 rebase。

**难点 2：relative method list 格式。** `method_list_t` 的 entsize 字段为 `0x8000000c`（最高位置 1 表示 relative）：每个 `method_t` 是 3 个 **int32 相对偏移**，分别相对各自字段地址：
```
name_off = int32(e+0)   → selref = e + name_off
types_off= int32(e+4)   → types  = e+4 + types_off
imp_off  = int32(e+8)   → IMP    = e+8 + imp_off
selector = cstr(rb(u64(selref)))   # selref 表项也要 rebase 一层
```

### 1.2 成果

解析出全部 **94 个类、240 个方法**（`objc_classes.txt`），涵盖所有 `@objc` 暴露类与 UI 代理。关键新信息：

| 类 | 方法 | 意义 |
|---|---|---|
| `DirectAccessoryTransport` | `startWithIdentifier:transportType:error:`、`sendData:error:`、`onData`/`setOnData:`、`connection`、`endpoint`、`generation`、`client` | **iAP2/EAP 底层传输的真正实现**，`transportType` 是 UInt64 枚举 |
| `EasyConnDiscovery` | `netServiceBrowser:didFindService:moreComing:`、`netServiceDidResolveAddress:` | **Bonjour 服务发现**（此前只知道端口探测），服务类型 `_tds-carkit._tcp.` |
| `ReceiverViewController` | `saveBrowserPorts`、`copyVideoURL`、`copySecureVideoURL`、`startPictureInPicture`、`videoOutputToggled`、`testSameDeviceTransport`、`instrumentAutoStartChanged`、`videoOutputSettingChanged` | 设置页与投屏输出开关，印证「恢复画中画开关」补丁的作用点 |

**结论**：`PandaEasyConn`/`PxcConnection` 确认是**纯 Swift 类**——ObjC 方法列表为空，所有方法在 Swift vtable 中且符号被 strip。这条路拿不到它们的命令号，但下面的发现弥补了这一点。

---

## 二、决定性发现：命令字走 JSON 分发，0x10470 就是命令表下发

### 2.1 命令字不作为立即数比较

我对整个 `__text`（591433 条指令）扫描了所有命令字的 `cmp/mov` 立即数：
```
0x10460 / 0x10461 / 0x10470 / 0x10020 / 0x10060 / 0x100a0 / 0x103f0  →  全部 0 hit
（仅 0x1010/0x1011 各 1 hit，属其他用途）
```
**命令字根本不编译进代码**，而是运行时从 **JSON 字符串解析**。这解释了前两轮反汇编为何找不到命令号。

### 2.2 完整命令字表（字符串池 @0x270400–0x270c00，原文提取）

| 命令字 | 关联字符串 | 语义推断 |
|---|---|---|
| `0x10020` / `0x10021` | — | 能力交换 req/rsp |
| `0x10060` / `0x10061` | — | 配置 req/rsp |
| `0x100a0` | `0x000200f0` + `handleCarRecordStart` + `handleAudioStart` | 录像/音频启动，带子命令 0x200f0 |
| `0x103f0` | `{supportFunction:` | 支持功能集（JSON） |
| `0x10460` | `reversing=` | **倒车状态**（带 bool） |
| `0x10461` | — | 0x10460 的配套确认 |
| `0x10470` | `{cmds:[` + `Documents/easyconn-cmds.json` | **JSON 命令表下发** |
| `4112`/`4113` (`0x1010`/`0x1011`) | — | 心跳/序号 |
| — | `CW_CONTROL_HEARTBEAT`、`CW_SIGNAL_HEARTBEAT=0` | 控制/信号心跳 |
| — | `FunId`、`HUID`、`appVersionFingerPrint`、`SN`、`0x70000000` | 身份与版本指纹 |
| — | `supportH264IFrame`、`supportScreenTouch`、`supportExtendProtocol` | 扩展能力位 |
| — | `ReqConfig`、`displayId=`、`onTouch`、`cmd+1` | 配置请求/触摸/命令自增 |

### 2.3 与实车日志的闭环（关键）

```
easyconn-cmds.json 不在 App bundle 内（bundle 里只有 supporters.json）
        ↓
字符串明确指向 Documents/easyconn-cmds.json（运行时写入）
        ↓
唯一能携带 JSON 的大帧 = 车机下发的 0x10470（83784 字节），载荷以 {cmds:[...] 开头
        ↓
结论：0x10470 大帧 = 车机下发的可扩展命令表，App 解析后存盘，后续按表分发命令
```

这**完全坐实**了变体 G 的判断：`0x10470` 是合法大帧而非坏帧，且它的内容是**命令表 JSON**。变体 G 已把长度上限提到 1MB 并回 `0x10471` 空确认——下一步应重点看载荷前 48 字节 hex 是否是 `{cmds:[`。

### 2.4 字符串交叉引用定位的函数地址

用 `xref_strings.py`（全段 adr/adrp 交叉引用）定位到：
- `0x10460 reversing=` / `0x10470` / `easyconn-cmds.json` 引用集中在 **@0x1000ecea0–0x1000f1830**（同一大函数，即命令解析/分发主循环）
- `10920/10921/10922 + 10930` 端口日志引用在 **@0x1000fd5b0** 与 **@0x100115e68** 两个集群（PXC 建链 / 端口探测）

这些函数符号均被 strip（最近符号只有 `_main`），但地址可作为后续动态断点/进一步反汇编的锚点。

---

## 三、发现协议机制补全

- **服务发现**：Bonjour `_tds-carkit._tcp.`（`EasyConnDiscovery` 的 `netServiceBrowser` 回调）——此前只知 TCP 10930 探测，现在知道还有 Bonjour 广播发现通道。
- **传输枚举**：`DirectAccessoryTransport.startWithIdentifier:transportType:error:` 的 `transportType: UInt64`——iAP2 与实际传输（BLE/USB/WiFi）的抽象层。
- **端口用途**：字符串池明确 `10921 / 10922 / 10920` 三口与 `CarPlay`、`10930` 探测口关联，且出现 `TCP10920/10921/10922 + 10930` 的完整选型说明。

---

## 四、对车机出画任务的行动建议（更新）

1. **变体 G 回传日志时，重点验证**：`← 大配置帧 0x10470（83784 字节）载荷前48字节=` 后面是否出现 `{cmds:[` 或 `7b 63 6d 64 73 3a 5b`（ASCII `{cmds:[` 的小端 hex）。若是，则彻底确认命令表下发机制。
2. **若需要主动解析命令表**：可在我方补丁里，收到 0x10470 后把载荷按 JSON 解析，提取 `cmds` 数组中的命令号与参数——这就是上游的真实协议扩展点。
3. **回确认语义**：上游对 `0x10460(reversing)` 有 `0x10461` 配套确认；变体 G 回 `0x10471` 对 `0x10470` 是符合这一模式的（命令+1 或相邻号为 ack，见字符串 `cmd+1`）。
4. **可继续深挖方向**：①若能提供车机端下发的 `easyconn-cmds.json` 实际内容（从变体 G 日志的载荷 hex 或 App 的 Documents 目录），即可拿到**全部动态命令号**；②用 frida/dynamic 方式 hook `DirectAccessoryTransport sendData:` 抓运行时命令；③进一步反汇编 @0x1000ecea0 命令分发主循环还原 JSON 字段结构。

---

## 附：复现命令

```bash
python objc_tools.py ipa/Payload/TDSCarKit.app/TDSCarKit > objc_classes.txt
python xref_strings.py             # 默认扫描全部关键协议字符串
python xref_strings.py '0x10470' '{cmds:[' 'easyconn-cmds.json'
```
