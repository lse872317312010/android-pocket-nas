# 网盘 M2：从上传到回执 / Drive M2: upload through receipt

**交付边界 / Deliverable.** 用真实 SFTP 将单个普通文件从主力端上传到家庭端，家庭端校验、处理重名并发布，客户端得到结果。初版以命令行复现；文件管理器能否把上传动作直接交给该流程是单独的集成项。

Send one ordinary file from the primary to the home over real SFTP. The home verifies and publishes it with collision handling, then the client receives the result. The CLI provides the reproducible entry point. A file manager's ability to initiate this workflow requires separate integration testing.

| 职责 / Role | 入口 / Entry point |
|---|---|
| 家庭端 / Home | `python3 scripts/drive_inbox.py ROOT`。提供家庭端可访问的专用测试根目录。 / Supply a dedicated test root writable by the home process. |
| 主力端或替身 / Primary or desktop stand-in | `python3 scripts/drive_upload.py SOURCE REMOTE_ROOT --config PATH`。REMOTE_ROOT 采用已配置的 rclone SFTP 远端路径，映射同一个测试根目录。 / Use the configured rclone SFTP path to the same test root. |
| 数据传输 / Transport | OpenSSH SFTP + rclone；身份、端口、监听与可信主机密钥按实际测试环境配置。 / Configure credentials, port, listener and verified host key for the actual test deployment. |
| 发布 / Publication | 家庭端复用 M1 提交程序；目标文件系统、进程权限与锁协作必须实测。 / Home reuses the M1 publisher. Verify filesystem capabilities, process permissions and lock cooperation. |

## 开发与验收约定 / Development agreement

优先配置已有软件，出现可复现缺口才写薄适配；仿真测试、故障复现和可修复失败持续推进，Android 用户交互留到目标系统验收。Linux CI 结果、电脑到家庭机、两部 Android 手机三类证据分别记录。待真机验证的项目单独记录；同时继续所有可独立推进的软件工作。仅当这些工作全部完成，且下一步确实依赖真机反馈时才暂停，并写明需要哪台设备、哪项操作和哪条观测结果。

Configure existing components first and write small adapters for reproducible gaps. Continue simulation, fault testing and recovery of fixable failures. Validate Android interactions on the target platform. Record Linux CI, desktop-to-home and Android-to-Android evidence separately. Track pending device checks while continuing every independent software task. Pause only after those tasks are exhausted and further progress requires physical-device feedback. Record the device, action and observation needed to resume.

**通过条件 / Pass conditions.** 输入和发布内容的 SHA-256 相同；相同内容重试返回同一目标，异内容冲突不覆盖原件。只有经过家庭端确认才显示发布成功。中断、重复请求及客户端超时不应破坏原文件。无回执时将结果记录为未确认，检查家庭端状态后再判定。

Input and published SHA-256 values match. Identical-content retries return the same target and distinct collisions preserve the original. Success requires home-side confirmation. Interruptions, repeats and client timeouts must preserve the original. Record missing receipts as unconfirmed and reconcile against home state.

### 文件名检查 / Filename checks

新上传的文件名须能用 UTF-8 表示，最多 255 字节。请避开 `.drive-commit-` 保留前缀、路径分隔符和 ASCII 控制字符。客户端在读取文件内容和传输前检查，家庭端在发布前再检查一次。无效请求只生成拒绝回执。查询旧编号仍可读取已有回执。

New uploads require a UTF-8 filename of at most 255 bytes. Avoid the reserved `.drive-commit-` prefix, path separators and ASCII control characters. The client checks before hashing or transferring the file. The home worker checks again before publication so it can record a rejection without publishing an unreceipted file. Existing receipt lookups remain available.

### 请求和回执格式 / Request and receipt format

上传请求和成功回执均为最多 8192 字节的 UTF-8 JSON 对象，只含 `name` 和 `sha256`。拒绝回执只含字符串 `error`。同一字段出现两次时，即使其中一个键用了 Unicode 转义，也拒绝处理。请勿将额外元数据放在回执里。遇到含糊的已有回执时，先保留原件、回执和暂存文件，对照家庭端实际文件核查，不能据此清理或替换。

Upload requests and success receipts are UTF-8 JSON objects of at most 8192 bytes, containing only `name` and `sha256`. A rejection contains only a string `error`. Duplicate keys, including escaped equivalents, are invalid. Keep additional metadata separate. If an existing receipt is ambiguous, preserve the source, receipt and staging files while checking the home copy. Do not infer success or proceed with replacement.

## 真机阻塞和证据 / Device dependencies and evidence

查看[首次真机清单](../checklists/DRIVE-M2-DEVICE.md)。需要能运行提交进程的家庭端、SFTP 服务与提交进程共同可访问的目录、以及该目录对锁/硬链接/fsync/重命名的支持。仅能通过 URI 访问的存储需要原生接口适配或改用通过探针的目录。原生文件管理器或 SAF 的兼容性、后台与机型性能分别以实测为准。使用用户数据之前先在专用目录验证。

Use the [first-device checklist](../checklists/DRIVE-M2-DEVICE.md). The home must run the publisher and expose a directory shared with the SFTP service whose lock, hard-link, fsync and rename behavior passes the probe. URI-only storage requires an adapter or a tested alternative directory. Qualify native file manager/SAF, background behavior and device performance independently. Use a dedicated directory for first-device validation.

## 超时后查询原回执 / Recover a lost acknowledgement

保留首次上传在标准错误输出中打印的 32 位编号，以及名称和内容均未改变的源文件。在原客户端使用相同的远端根目录和配置运行以下命令。查询只读取该编号的回执，复用原上传的 SHA-256 和目标名校验。成功时输出家庭端实际文件名，包括重名时的编号。

Keep the 32-character ID printed to stderr during the original upload and the source file with its original name and contents. On the original client, use the same remote root and config. This read-only lookup verifies the receipt against the source digest and allowed destination names, then prints the published name on success.

```sh
python3 scripts/drive_upload.py "$source" "$remote" --config "$cfg" --check-attempt "$id" --timeout 30
```

家庭端仍在处理时可以稍后用同一编号再查。超时表示发布状态仍未确认。若客户端在请求提交前断开，家庭端可能永远不会生成该回执。收到拒绝回执或源文件不匹配时，命令以非零状态退出。查询验证的是当时的发布记录；要核实当前远端内容，可下载并校验。

If the home worker is still processing, repeat the lookup later with the same ID. A timeout leaves publication unconfirmed. An interruption before request submission can leave the attempt without a receipt indefinitely. A rejection receipt or source mismatch exits nonzero. The receipt records publication at the time of upload. Download and hash the remote object to verify its current contents.

### 提交前中断与空间回收 / Interrupted staging and space recovery

客户端为每次普通上传创建独立编号。若载荷或临时请求的复制在提交前报错或被 Ctrl-C 中断，客户端等待传输子进程退出，用 rclone 尝试清除本次编号的暂存目录。清理最多额外等待 5 秒，客户端保留最初的失败结果。其他编号、已发布文件和回执保持原状。

Each normal upload owns a fresh attempt ID. If copying the payload or temporary request fails or is interrupted by Ctrl-C before submission, the client waits for the transfer subprocess to exit, then uses rclone to reclaim that attempt's staging directory. This best-effort step allows up to five extra seconds and preserves the original failure. Other attempts, published files and receipts remain available.

一旦开始将临时请求重命名为 `request.json`，家庭端就可能已经接受提交。此后若断线，保留编号，按上文查询原回执。若进程被强杀或家庭端一直离线，暂存文件可能留存。仅凭目录的年龄、大小或缺少提交标记无法认定上传已停止。

Once the rename to `request.json` begins, home may have accepted the request even if the reply is lost. Keep the ID and use the receipt lookup above. A killed process or an unreachable home can leave staged data behind. Directory age, size or a missing request marker alone cannot establish that a sender has stopped.

**旧暂存目录的人工恢复 / Manual recovery of older staging.** 如确需回收空间，先停止该测试根的所有上传端、SFTP 写入会话及家庭端 worker，并核对准确的上传编号。已有回执或 `request.json` 的任务交给 worker 恢复。对确认已放弃且两者均不存在的编号，可先将该单个目录移到同卷、收件箱之外的隔离目录。检查后再删除以释放空间。撤销隔离时保持写入停止，将目录移回原编号位置，确认该位置空闲后再操作。恢复服务后用新编号重试上传。

If space is needed, quiesce all uploaders, SFTP write sessions and the home worker for this root and verify the exact attempt ID. Let the worker recover attempts with a receipt or a ready request. For a confirmed abandoned ID with neither, move only its directory to quarantine outside the inbox on the same volume. Inspect it before deleting it to release space. To undo quarantine, keep writers stopped, verify the original location is free and move the directory back. Resume services and use a fresh ID to retry the transfer.

## 查找上传编号 / Find an upload ID

如果换机后没有原来的编号，在[只读入口](SFTP-EXPORTS.md)上列出已发布文件。将 `view:` 和配置文件替换成自己的测试环境。无需原文件、收件箱写权限或家庭端的新服务。

To find a lost upload ID, use the [read-only view](SFTP-EXPORTS.md) configured for your test drive. The original upload, a writable inbox and a new home service are unnecessary.

```sh
python3 scripts/drive_list.py view: --config ./reader.conf --limit 25
```

- 从 `files` 中选择实际名称和 `attempt`，按后文取回。每个成功编号单独一行，同一文件可对应多次上传。大小来自当前目录，`expected_sha256` 来自发布回执。清单不下载文件内容，`contents_verified` 始终为 `false`。本地清理前仍需只读复核或下载并核对。
- 用非空的 `next_after` 作为下一次的 `--after`。编号按字典顺序排列，与上传时间无关。即使这一页全是跳过项，也要检查游标。扫描期间如发生新上传，请从第一页重新列出。
- `skipped` 分列家庭端拒绝、无效回执和当前缺件。不会输出拒绝原文。没有回执的文件、临时项和目录不在清单内。远端操作失败或超时会返回非零状态，无半页输出。
- 每次通过 [rclone lsjson](https://rclone.org/commands/rclone_lsjson/) 读取顶层目录信息，再用 [rclone cat](https://rclone.org/commands/rclone_cat/) 读取选中的回执。`--limit` 限制每次检查的编号数（默认 25，范围 1 到 100），顶层目录本身仍需完整列出。远端操作共用 60 秒的默认时限，可用 `--timeout` 修改。清单含个人文件名，请勿直接公开。

- Choose a published name and its `attempt` in `files`, then follow the download instructions below. Several attempts can point to the same file. The current size comes from the directory and `expected_sha256` from the receipt. No payload is fetched. `contents_verified` stays `false`. Verify by full readback or download before local cleanup.
- Pass a non-null `next_after` to `--after`, even when the page contains only skipped attempts. IDs sort lexically, independent of upload time. Start over to discover new uploads made during a scan.
- `skipped` distinguishes rejected uploads, invalid receipts and missing files. Private rejection details, files without receipts, temporary names and directories are omitted. A remote error or timeout exits nonzero without returning a partial page.
- Each call lists top-level metadata with [rclone lsjson](https://rclone.org/commands/rclone_lsjson/) and reads selected receipts with [rclone cat](https://rclone.org/commands/rclone_cat/). `--limit` bounds the number of attempts checked (default 25, range 1 to 100). Directory metadata is still listed in full. The default total remote timeout is 60 seconds, adjustable with `--timeout`. Keep filenames in the output private.

## 原件仍在时只读复核 / Check an existing original without saving a second copy

保留原名和原件，选择首次上传的编号。在可信网络上使用只读配置，核对路径、编号和可用流量。以下命令会传回整个文件的字节，不会把第二份完整文件存到本机。

Keep the original file and basename. Use the original upload ID and a trusted read-only profile. Check the paths and available data allowance. This transfers the **entire** file without saving a second copy on the client.

```sh
python3 scripts/drive_verify.py "$source" view: "$id" --config "$cfg" --timeout 300
```

- 先核对本机 SHA-256 与上传回执，沿用原来的重名规则。再用 [rclone hashsum --download](https://rclone.org/commands/rclone_hashsum/) 读取家庭端当前文件，在客户端计算 SHA-256。核对前后长度、实际文件名，以及本机文件身份和修改记录。默认 300 秒用于远端操作。
- 仅成功时输出含 `contents_verified: true` 的 JSON。可检测到的换件、内容不符、断线、超时或工具不兼容均返回非零状态。此命令不会清理文件，也不授予删除许可。核对只能说明本次读到的内容，无法保证后续可用性或代替独立备份。若需离线使用，按下节取回。
- The client matches the local SHA-256 and original name to the receipt using the upload collision rules. It reads the current home file with [rclone hashsum --download](https://rclone.org/commands/rclone_hashsum/) and computes its SHA-256 on the client. It checks the published size before and after, the exact name, and the local file identity and timestamps. The default 300 seconds cover remote operations.
- Only a successful readback prints JSON with `contents_verified: true`. Detected replacements, mismatches, disconnects, timeouts and unsupported output fail with a nonzero status. This command never cleans up or authorizes deletion. It verifies the bytes read during this check. Keep independent backups. Follow the next section to retrieve an offline copy.

## 凭回执取回一个文件 / Retrieve one file by receipt

在已有的[只读入口](SFTP-EXPORTS.md)中，用上传时的 32 位编号选择文件。假设 `view:` 只提供 `files/` 和 `receipts/`，`downloads` 为已存在的专用本机目录。用真实的测试编号和私有配置路径替换示例值。取回时无需原上传文件或收件箱的写权限。

Use a 32-character upload ID on the [read-only export](SFTP-EXPORTS.md). Here `view:` exposes only `files/` and `receipts/`. Choose an existing private local directory and substitute the test ID and private config path. The original source and inbox access are unnecessary.

```bash
python3 scripts/drive_download.py view: 0123456789abcdef0123456789abcdef ./downloads --config ./reader.conf
```

- 先用 [rclone lsjson --stat](https://rclone.org/commands/rclone_lsjson/) 检查单个回执及文件，按回执中的实际名称取回。[rclone cat](https://rclone.org/commands/rclone_cat/) 直接把字节写入目标卷上的一个私有临时文件。关闭传输后回读并核对长度与 SHA-256。成功只输出本机路径。家庭端缺件、回执无效或散列不符时保留已有本机文件。
- Check the individual receipt and file with [rclone lsjson --stat](https://rclone.org/commands/rclone_lsjson/), then use the actual published name from the receipt. [rclone cat](https://rclone.org/commands/rclone_cat/) streams into one private file on the destination volume. The client checks the length and reads the file back to verify its SHA-256. Only a verified local path is printed. Missing objects, invalid receipts and digest mismatches leave existing local files intact.
- 同名同内容复用已有副本。同名异内容默认加编号，重试不会继续增加副本。仅显式添加 `--replace` 才允许校验后替换本机同名文件。下载和本机清理不会删除家庭端原件。请在同步目录之外使用。
- Identical content reuses a matching local copy. Distinct content gets a numbered name and retries reuse it. Add `--replace` only to replace the canonical local file after verification. Use a directory outside any sync job so that local cleanup stays local.
- 沿用[本机提交程序](DRIVE-M1.md)的专用目录、锁、硬链接和原子更名要求，每个并发下载预留一份完整文件的临时空间，另留文件系统开销。重试时已有文件仍占空间。默认 300 秒限制远端操作，另计本机校验与提交。进程被强制终止可能留下 `.drive-commit-*` 暂存项。只信任已核对主机密钥的家庭端及其回执，散列不能独立证明来源。
- The [local publisher](DRIVE-M1.md) requires a trusted directory, locking, hard links and atomic rename. Budget one temporary file per concurrent download plus filesystem overhead, in addition to any existing copies. The default 300 seconds covers remote operations. Allow separate time for local verification and publication. A forced stop can leave private `.drive-commit-*` entries. Trust the pinned home server and its receipts. A hash alone cannot authenticate the origin.
- Linux 回环用例覆盖 OpenSSH 中文重名文件、只读配置、相同大小与时间戳的冲突、损坏原件和重试。另用独立小卷模拟写满、保留旧文件和缩小后重试。手机 SAF 和真实网络仍须分开验证。
- Linux loopback scenarios exercise a numbered UTF-8 name on OpenSSH, a read-only profile, equal-size and equal-time conflicts, damaged content and retries. A small, isolated volume also exercises full storage, original preservation and a smaller retry. Android SAF and real networks still require separate checks.
