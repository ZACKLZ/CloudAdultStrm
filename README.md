# CloudAdultStrm — 115 成人 STRM 自动化管家

[![MoviePilot](https://img.shields.io/badge/MoviePilot-v3%20%7C%20v2-6366f1)](https://github.com/jxxghp/MoviePilot)
[![Zero FUSE](https://img.shields.io/badge/115%20%E6%93%8D%E4%BD%9C-%E9%9B%B6%20FUSE%20%2F%20%E7%BA%AF%20WebDAV-10b981)](#核心设计理念)
[![Safety](https://img.shields.io/badge/%E5%AE%89%E5%85%A8%E6%9C%BA%E5%88%B6-4%E9%87%8D%E6%8A%A4%E6%A0%8F%20%2B%20%E7%BB%9D%E4%B8%8D%E5%88%A0%E7%9B%AE%E5%BD%95-f59e0b)](#四重删片防误删护栏)
[![License](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

> 一款面向所有 **115 网盘 + CloudDrive2 + STRM（OneStrm / Symedia）+ 刮削器（NGi / MDC-NG / MetaTube）+ Emby / Jellyfin** 用户的开源 MoviePilot 插件。  
> 打通成人片库从 **云端下载清洗入箱 → STRM 硬链刮削 → Emby 看完即删联动清理 115 源文件 → 三端一致性巡检** 的全自动闭环，**彻底摆脱宿主机定时脚本与 1Panel 强依赖**。

---

## 为什么需要它？

在 115 + STRM 成人片库的工作流中，现有工具各自存在几处空白：

| 常见痛点 | 传统做法的隐患 | CloudAdultStrm 的解法 |
|---|---|---|
| 115 离线/磁力下完夹带广告、域名、杂图、嵌套文件夹 | 直接扫 STRM 会产生大量垃圾条目，或刮削失败 | **云端整理入箱**：纯 WebDAV 提纯番号/片名、清理杂文件、平铺秒移进干净入箱目录 |
| 在 Emby 看完片顺手点删除，只能删本地 STRM | 115 源文件常年堆积占满网盘，手动找片删极麻烦 | **Emby 删片清 115**：监听 Emby Webhook，经 4 重安全校验后精准单删 115 源文件与本地入箱 STRM |
| 普通同步删插件不懂成人库「洗版 / 破解升级」 | NGi 自动洗版替换旧版 STRM 时，可能把网盘里的新/旧资源误删 | **冷却等待 + 同目录兄弟 STRM 检测 + 洗版回收站检测 + 硬链数校验 + 批量熔断** |
| 刮削器把文件名改得面目全非（如 `UC` 改 `LTX破解-C`） | 按文件名反查 115 原文件经常失配 | **通用 SQLite Inode 索引**：不绑死任何刮削器，只要入箱到成品库走硬链即可 100% 精准反查 |
| 宿主机挂载 FUSE 移动/删除网盘文件 | FUSE 容易触发风控、卡 IO 或扫库误删整个文件夹 | **零 FUSE、不读视频流、代码级硬拒绝删除任何云端目录** |

---

## 完整工作流

```mermaid
flowchart LR
    A["AVdb / 115 离线下载<br/>云端下载暂存目录"] -->|"① 云端整理入箱<br/>(CD2 WebDAV 提纯/清杂/秒移)"| B["115 云端干净入箱目录<br/>(纯平铺视频文件)"]
    B -->|"OneStrm / Symedia<br/>增量生成 STRM"| C["本地入箱 STRM 目录"]
    C -->|"NGi / MDC-NG / MetaTube<br/>硬链接刮削入库"| D["本地成品媒体库<br/>(STRM + NFO + 封面)"]
    D -->|"Emby / Jellyfin 播放"| E["看完在 Emby 直接删除"]
    E -->|"library.deleted Webhook"| F["② Emby 删片清 115<br/>(4 重防误删护栏 + Inode 反查)"]
    F -->|"校验通过 → 单文件 WebDAV DELETE"| B
    F -->|"同步清理孤立入箱 STRM"| C
    C -.->|"③ 每日定时只读巡检<br/>+ 刷新 Inode 索引"| G["可视化健康审计看板"]
    D -.-> G
```

---

## 四大功能一览

### 1. 连接与目录（告别复杂文本配置）
- **单框多选分区**：下拉勾选预设分区（`JP` / `EN` / `CN` / `KR` / `VR`），或直接在框内输入任意自定义子目录名（如 `FC2`、`动漫`）按回车即可生成胶囊标签。
- **5 项独立根目录**：按数据流向逐项填入 5 个根目录，插件自动拼出各分区映射，无需手写管道符：
  1. `115 云端下载暂存目录`（如 `/115open/云下载/adult`）
  2. `115 云端干净入箱目录`（如 `/115open/media/adult/inbox`）
  3. `本地入箱 STRM 目录`（MoviePilot 容器视角）
  4. `本地成品媒体库目录`（MoviePilot 容器视角）
  5. `Emby / Jellyfin 媒体库目录`（可选，解决容器内外路径前缀不一致）
- 极少数异构目录结构可在折叠的 **「高级：额外自定义异构路径映射」** 中补充。

### 2. 云端整理入箱（WebDAV 免 FUSE）
- **分区定制清洗**：
  - `JP`：精准提取标准番号 / `FC2-PPV` / 数字前缀番号，保留 `UC` / `U` / `C` / `LTX` / `4K` / `CD1` 等有效后缀，自动剔除赌博广告域名与小于阈值的小体积广告视频。
  - `EN`：自动清洗片商日期格式、剥离中字噪声并归一为 `-C`，遇到无英文字符的异常脏文件名自动移入 `_QUARANTINE` 隔离，绝不强行入箱。
  - `CN`：精准识别常见国产厂牌编号（`91CM` / `MD` / `MSD` / `TM` / `XK` / `PMC` 等）及中文片名规范化。
  - 其他自定义分区：自动走通用安全清洗规则。
- **防覆盖与并发保护**：WebDAV `MOVE` 强制带 `Overwrite: F`，搬运前做 `PROPFIND` 检查，搬运后做二次确认；代码层硬禁止删除任何云端目录。

### 3. Emby / Jellyfin 删片清 115
- 直接复用 MoviePilot 原生 Webhook 通道监听 `library.deleted` / `ItemDeleted`，无需额外开放端口或部署第三方监听服务。
- 无论刮削器如何重命名成品库 `.strm`，通过本地 SQLite **Inode 硬链索引**（及实时回退扫描）精准定位对应的入箱 `.strm` 及其内部指向的 115 源文件真实路径。

#### 四重删片防误删护栏

| 护栏 | 防护场景 | 处理行为 |
|---|---|---|
| **① 路径白名单** | 误触普通影视库或其他非托管目录 | 不在配置分区内的删除事件直接静默忽略 |
| **② 冷却 + 洗版避让** | NGi / 刮削器洗版升级或重命名 | 等待冷却秒数后复查：若同目录有新 `.strm` 或近期存在 `.ngi-wash-recycle` 洗版活动，自动跳过 |
| **③ 硬链唯一 + 目录边界** | 同一片源在库中仍存在其他硬链，或 STRM 指向异常路径 | 强制校验入箱 `.strm` 的 `st_nlink == 1` 且解析出的云端路径严格位于 `cloud_inbox` 内；WebDAV 删前强制 `PROPFIND` 拒绝目录 |
| **④ 滑动窗口批量熔断** | Emby 误删整个资料库 / 异常扫库风暴 | 默认 60 秒内超过 5 条删片事件立即熔断，停止所有云端删除并推送高优告警 |

### 4. 媒体库健康巡检与审计看板
- 定时只读核对每个分区的 **入箱 STRM 数、未硬链数、成品库 STRM 数、缺 NFO / 坏 XML / 缺封面图** 状态，并同步刷新 Inode 硬链索引库。
- 插件详情页内置 **可视化审计看板**：一屏查看三端健康状态、最近云端整理统计、以及每一条 Emby 删片联动的命中/跳过/熔断审计记录。

---

## 安装方式

### 方式一：通过 MoviePilot 插件市场安装（推荐）
1. 在 MoviePilot **「设定 → 插件市场」** 中添加本仓库地址：
   ```text
   https://github.com/ZACKLZ/CloudAdultStrm
   ```
2. 在插件市场搜索 **「115成人STRM管家」** 点击安装即可。

### 方式二：通过 MoviePilot v3 本地插件仓库安装
1. 将本仓库目录放到 MoviePilot 配置目录下（例如 `/config/local_plugin_repo`）。
2. 在 `docker-compose.yaml` 中为 MoviePilot 添加环境变量：
   ```yaml
   environment:
     - PLUGIN_LOCAL_REPO_PATHS=/config/local_plugin_repo
   ```
3. 重建容器后，在插件市场即可直接看到并安装本地版 **115成人STRM管家**。

---

## 上手与安全切换建议

1. **先用双演练模式跑通**：插件默认开启「云端整理演练模式」和「删片联动演练模式」，首次配置保存后可勾选 **「保存后立即整理一次」** 与 **「保存后立即巡检/建索引」**，在看板中确认分区计数与索引无误。
2. **演练验证 Emby 删片**：在 Emby 开启指向 MoviePilot 的 Webhook（勾选 `library.deleted`），挑 1 部无关紧要的片子点删除，等待 15 秒收到「演练模式命中通知」并核对拟删 115 路径准确后，再关闭演练开关进入正式模式。
3. **OneStrm 关键防坑提醒**：OneStrm 的 115 同步路径 `path115` 应**只包含入箱目录**（如 `/media/adult/inbox`），**切勿包含成品库目录**，防止定时全量同步误清刮削硬链产物。
4. **硬链模式要求**：刮削器（NGi / MDC-NG 等）从本地入箱 STRM 目录输出到成品库时请使用 **硬链接模式**，以支持通用 Inode 精准反查。

---

## 配套生态项目

本插件与以下优秀项目天然互补，组合后可形成完整的「**发现/订阅下载 → 云端洗名入箱 → STRM 生成 → 刮削硬链 → Emby 播放与看完即删**」全自动流水线：

| 环节 | 推荐项目 | 项目地址 | 作用 |
|---|---|---|---|
| **插件宿主** | **MoviePilot** | https://github.com/jxxghp/MoviePilot | 提供 v3/v2 插件运行环境、定时调度、消息通知与 Emby Webhook 接收 |
| **订阅与采集下载** | **AVdb** (`AVdb-Only`) | https://github.com/li-peifeng/AVdb-Only （[使用文档](https://docs.peifeng.li/docs/post-11/page-41)） | JavDB 订阅/演员追踪、色花堂等站点采集与自动推送 115 离线下载 |
| **元数据刮削与洗版** | **NGi** (`MDC-NGi`) | https://github.com/li-peifeng/NGi | Rust + Next.js 高速刮削器，支持硬链接输出、NFO/封面生成与洗版升级 |
| **网盘挂载 / WebDAV** | **CloudDrive2** | https://www.clouddrive2.com | 提供 115 WebDAV 协议接口（本插件仅调用 WebDAV，无需宿主机 FUSE 挂载） |
| **STRM 生成** | **OneStrm** / **Symedia** | 按个人偏好选用 | 监听干净的 115 入箱目录并自动生成本地 `.strm` 文件 |

---

## 本地测试

```bash
python3 -m unittest -v tests/test_cloudadultstrm.py
```

## License

[MIT](LICENSE)
