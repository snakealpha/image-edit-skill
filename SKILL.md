---
name: image-edit-skill
description: Edit or compress JPEG and PNG photos, attach Films-Mgr roll metadata as searchable XMP sidecars, retrieve RAW originals from Immich stacks, render simple positives, and return derivatives to a mounted photo archive. Use for film-scan metadata and photo work that spans Films-Mgr, Immich, and a workstation.
---

# 照片编辑与胶片元数据

使用本目录的 `image-edit` CLI。安装、环境变量、路径映射和命令见 [工作流](references/workflows.md)。CLI 返回 JSON，便于核对实际文件和归档操作。若 Windows 的旧终端找不到命令，本机安装也可通过 PowerShell 运行 `& (Join-Path $env:USERPROFILE 'AppData\Local\image-edit-skill\venv\Scripts\image-edit.exe')`。

- **选准照片和卷号。** 从用户提供的文件、Immich 照片或堆叠确认对象，用 `film roll` 按唯一卷号查询 Films-Mgr。逐帧信息按用户提供或可核实的对应关系填写。仅有拍摄月份范围时写入卷信息，扫描日期单独记录。
- **用 XMP 写入胶片信息。** `film tag` 为选定文件写入 `原文件名.扩展名.xmp`，同时生成 Immich 可搜索的卷号、片种等标签。`xmp set` 用于普通标签、描述、星级和确切拍摄时间。对批次先用 `--dry-run` 检查范围。修改已归档的 XMP 后，在 Immich 运行 Sidecar Discover 或 Sync。
- **按归档依据回存。** 预览 `film publish` 或 `immich return` 的目的地。优先采用已登记且能验证的 `scanPath`。常规修图可沿用堆叠中已确认的成片目录。目录未登记或有多个候选时，依据现有目录和用户意图确定 `--dest-dir`。相册 URL 只用于定位照片。
- **保留 RAW 与输出的对应关系。** 用 `immich stack` 核对成员，再用 `immich fetch-raw` 写入工作目录。同一工作目录中的 `image-edit-job.json` 随 RAW 一起交接，回存时依赖它。图库扫描完成后可用 `immich restack` 预览堆叠变更；仅在用户要求关联时加 `--apply`。
- **新文件承载编辑结果。** 用 `compress` 裁切、缩小或降低 JPEG 质量；透明 PNG 转 JPEG 时明确选背景色，也可保留 PNG 并减少颜色数。`raw-render` 适用于普通正片 RAW 的快速预览。彩负反转和橙罩校正用现有修图软件完成。
