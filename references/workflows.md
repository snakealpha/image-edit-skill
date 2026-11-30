# 安装和工作流

## 在修图电脑或 Agent 环境安装

Python 3.11 或以上。安装目录为本项目根目录。基础功能和可选的 LibRaw 解码都使用各平台的 Python wheel。

| 系统 | 基础安装 | 含 RAW 出图 |
| --- | --- | --- |
| Windows 64 位 | `python -m pip install .` | `python -m pip install ".[raw]"` |
| macOS | `python3 -m pip install .` | `python3 -m pip install ".[raw]"` |
| Linux | `python3 -m pip install .` | `python3 -m pip install ".[raw]"` |

可以安装到虚拟环境。随后运行 `image-edit --help`，或者用同一个环境的 Python 执行 `python -m image_edit --help`。已有 wheel 时把 `.` 换成 wheel 路径，RAW 版本在路径后保留 `[raw]`。

推荐使用 64 位 CPython 3.11。Intel Mac 的 RAW 依赖使用仍提供 x86-64 wheel 的 rawpy 0.25.1 系列，Apple Silicon、Windows x64 和常见 Linux 发行版使用较新的版本。对家庭域名、单标签局域网主机和私有 IP，CLI 直接连接服务，以免系统代理接管局域网请求。

其他 Agent 可以从 [GitHub](https://github.com/snakealpha/image-edit-skill) 克隆或安装整个技能目录。让 Agent 在其技能目录中读取根目录的 `SKILL.md`，并在它实际执行命令的机器上安装 CLI。两台机器协作时，可以复制取片工作目录到修图电脑。

| 环境变量 | 含义 |
| --- | --- |
| `IMMICH_URL` | 默认 `http://127.0.0.1:2283`。跨机器使用时改为 Agent 能访问的 Immich 服务地址，也接受以 `/api` 结尾的基础地址。 |
| `IMMICH_API_KEY` 或 `IMMICH_API_KEY_FILE` | 当前 Immich 账号的专用密钥。后者指向只包含密钥的本地文件。 |
| `FILMS_MGR_URL` | 默认 `http://127.0.0.1:8768`，也接受以 `/api/v1` 结尾的地址。 |
| `IMAGE_EDIT_NAS_ROOT` | 当前系统上的图库根目录。macOS 和 Linux 使用本机的 SMB/NFS 挂载点。 |
| `IMAGE_EDIT_NAS_UNC` | 用于解释 Films-Mgr `scanPath` 的 Windows UNC 或 SMB 根目录，例如 `smb://archive-nas/media/photos`。Windows 可使用实际 UNC 作为默认本机根目录。 |
| `IMAGE_EDIT_NAS_UNC_ALIASES` | 同一个归档根目录的其他 UNC/SMB 写法，多个用分号隔开。 |
| `IMMICH_EXTERNAL_MOUNT` | Immich 容器看到的图库前缀，默认 `/photos`。 |

除 API Key 以外，以上设置也可写入本机的 JSON 对象。Windows 默认位置为 `%LOCALAPPDATA%\image-edit-skill\config.json`，macOS 和 Linux 为 `${XDG_CONFIG_HOME:-~/.config}/image-edit-skill/config.json`。`IMAGE_EDIT_CONFIG` 可以指定其他配置文件，环境变量优先。

例如在 macOS 挂载 SMB 共享后，使用 `--nas-root /Volumes/media/photos`；Linux 可用 `--nas-root /mnt/archive/photos`。把路径指定到 Immich 索引的图库根目录这一层。

## 压缩、裁切和快速 RAW 出图

```text
image-edit compress "large.jpeg" "small.jpg" --quality 72 --max-edge 2400
image-edit compress "scan.png" "crop.png" --crop 20 40 1800 1200 --png-colors 128
image-edit compress "alpha.png" "small.jpg" --flatten "#ffffff" --quality 72
image-edit raw-render "DSC0001.NEF" "DSC0001-preview.jpg" --white-balance camera --auto-bright --max-edge 2400
```

裁切坐标以按 EXIF 旋转后的像素为准，依次是左上角 X、Y、宽、高。PNG 默认用无损优化，`--png-colors` 会做有损调色板量化。普通压缩在新文件没有变小时退出，可放宽参数或用 `--allow-larger` 作格式转换。已有 XMP 会随衍生文件复制，JPEG/PNG 压缩保留兼容的嵌入 EXIF、ICC 和 XMP。RAW 简单出图用相机或自动白平衡转为 sRGB，已有 RAW 旁车会复制；需要确切拍摄时间或胶片信息时可再写 XMP。

## 写入卷信息

```text
image-edit film roll 2026-036
image-edit film tag --roll 2026-036 --dry-run "01.tif" "02.tif"
image-edit film tag --roll 2026-036 "01.tif" "02.tif"
image-edit film tag --roll 2026-036 --frame 01 --scanned-on 2026-12-01 --scanner "Epson V850" "01.tif"
image-edit xmp show "01.tif"
image-edit xmp set "01.tif" --tag "地点/上海" --rating 4 --description "夜景试扫"
```

- 从 Films-Mgr 读取卷号、品牌、片种、规格、标称 ISO、实际 EI、相机、拍摄月份及显影信息。自定义 XMP 命名空间是 `urn:films-mgr:xmp:film:1.0/`。生成的 `digiKam:TagsList` 和 `dc:subject` 包含 `介质/胶片`、`卷号/2026-036`、`胶片/Ilford/HP5 Plus` 这类标签。Immich 搜索用这些标签；详细字段可用 `xmp show` 查看。
- 读写优先采用 `01.tif.xmp`；只有 `01.xmp` 时，复制其内容为这张图专属的旁车。原有的其他 XMP 字段保留。JPEG、PNG、TIFF 等可读取的嵌入 XMP 标签也会并入。重新指定另一卷时用 `--replace-roll`；它只替换该工具管理的卷信息和标签。
- `--frame` 一次只用于一张图。确切拍摄时刻可通过 `xmp set --capture-time "2026-11-20T21:08:00+08:00"` 写入。卷记录只有月份时保留月份粒度。

## 将胶片成片摆到 NAS

```text
image-edit film publish --roll 2026-036 --dest-dir "film-roll/2026-036" --dry-run "01.jpg" "02.jpg"
image-edit film publish --roll 2026-036 --dest-dir "film-roll/2026-036" "01.jpg" "02.jpg"
```

`film-roll/2026-036` 是示例目录，先核对自己的归档习惯。卷记录的 `scanPath` 已指向当前图库中一个存在的目录时可省略 `--dest-dir`。写入后在 Immich 的「管理 → 外部图库」手动扫描或等定时扫描。新旁车用 **Discover**，已有旁车内容更新用 **Sync**。从一次实际发布中核对一个代表性资产的卷号和片种标签。必要时按用户请求把确认后的扫描目录或相册链接写回 Films-Mgr。

## 从 Immich 取 RAW 并返回成片

1. 使用照片页 URL 或资产 UUID 查询堆叠。用堆叠 UUID 时加 `--stack-id`。

   ```text
   image-edit immich stack "<Immich 照片 URL>"
   image-edit immich fetch-raw "<Immich 照片 URL>" --work-dir "jobs/frame-01"
   ```

   需要 `asset.read`、`stack.read` 和下载原件所用的 `asset.download`。堆叠有多个 RAW 时用 `--raw-id` 选定一个。电脑有 NAS 挂载时可传 `--nas-root`，从挂载读取 RAW 和它旁边的 XMP。工作目录可交给修图电脑，里面的 `image-edit-job.json` 记录来源。

2. 把导出的新文件送回 NAS。已选的成片路径或堆叠中唯一的成片目录可作为数字照片的默认位置；有胶片卷时加 `--roll` 使用卷的扫描目录和元数据。如无明确目录，传 `--dest-dir`。使用不同的输出名可保留旧版本。

   ```text
   image-edit immich return --work-dir "jobs/frame-01" --dry-run "jobs/frame-01/DSC0001-edit.jpg"
   image-edit immich return --work-dir "jobs/frame-01" "jobs/frame-01/DSC0001-edit.jpg"
   ```

3. 扫描外部图库后取得新成片的 Immich URL。关联前核对预览，再执行 `--apply`。Immich v3 合并时沿用原封面，堆叠 ID 可能更新。API Key 需额外有 `stack.create`，账号本身还要有修改相关资产的权限。每次关联一张成片。

   ```text
   image-edit immich restack --work-dir "jobs/frame-01" "<新成片 URL>"
   image-edit immich restack --work-dir "jobs/frame-01" "<新成片 URL>" --apply
   ```

## 上游文档

- [Immich XMP 读写字段](https://docs.immich.app/features/xmp-sidecars/)
- [Immich 外部图库](https://docs.immich.app/features/libraries/)
- [Immich v3.4.2 API](https://github.com/immich-app/immich/blob/v3.4.2/open-api/immich-openapi-specs.json)
- [rawpy 支持的平台和格式](https://github.com/letmaik/rawpy)
