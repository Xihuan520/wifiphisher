# wifiphisher 合规安全数据验收报告

- 生成时间：2027-01-02 07:06:21 UTC
- 运行目录：`/home/user/wifiphisher-mirror-20270101-051938`
- 最新元数据提交：`8b8faaba89aedf83104ce25b009898c0ecb95f9c`
- 总体状态：**passed**

## 自动检查

| 检查项 | 状态 | 关键结果 |
|---|---|---|
| git_fsck | pass | `{"exit_code":0,"missing_or_errors":[],"stderr_tail":""}` |
| git_count_objects | pass | `{"stdout":"count: 26\nsize: 228\nin-pack: 10799\npacks: 4\nsize-pack: 346951\nprune-packable: 0\ngarbage: 0\nsize-garbage: 0","stderr":""}` |
| local_git_refs | pass | `{"exit_code":0,"stderr":"","total":460,"counts":{"archive":410,"heads":14,"remotes":28,"tags":8},"sample":[{"sha":"52f3b7fab1ecdafc55bb9bfaaa2625f847fadd6c","ref":"refs/archive/pr/10/head"},{"sha":"578ceef5e39fdd573d96e99e1ebde36ae474e6e4","ref":"refs/archive/pr/10/merge"},{"sha":"27c28d9c7ebd916ff370b16092cb46482726aafa","ref":"refs/archive/pr/1000/head"},{"sha":"964a3ce99cf8ae2c6551591bd42704c622128710","ref":"refs/archive/pr/1001/head"},{"sha":"e8e9dd660c24cbe47f0d462a678c1f268ad7ab14","re...` |
| target_remote_refs | pass | `{"exit_code":0,"count":432,"stderr_tail":""}` |
| metadata_head | pass | `{"sha":"8b8faaba89aedf83104ce25b009898c0ecb95f9c","stderr":""}` |
| all_metadata_json_parse | pass | `{"json_files":1684,"errors":[],"error_count":0}` |
| issue_pr_thread_files | pass | `{"index":1640,"issues":1351,"pulls":289,"missing":[],"missing_count":0}` |
| pr_patch_pair_coverage | pass | `{"pr_metadata":289,"patch_files":578,"missing_pr_numbers":[],"missing_count":0}` |
| original_pr_manifest_hashes | pass | `{"entries":574,"mismatches":[],"mismatch_count":0}` |
| recovered_git_attachments | pass | `{"records":328,"missing":[],"missing_count":0,"hash_errors":[],"hash_error_count":0,"parse_error":null}` |
| attachment_file_inventory | pass | `{"files":1330,"by_extension":{".png":730,".jpg":162,".svg":158,".gif":102,".txt":64,".ico":33,".exe":22,".gz":16,".whl":14,".jpeg":12,".zip":10,".jsonl":4,".pdf":3},"by_top_directory":{"threads":1316,"pypi":3,"15f0e640ecdfe9a1.png":1,"1aec5eece0e1c573.jpg":1,"1fb9d7146b7e52fd.png":1,"30b3373c09d5686f.svg":1,"8ac31e1365d6dffc.png":1,"a13696db34ea906a.svg":1,"aacfe9430b32c82d.png":1,"d5497758e3fd2db4.png":1,"d686eea439ed1103.png":1,"d8e33209431b78a6.png":1,"manifest.jsonl":1}}` |
| discussion_metadata | pass | `{"json_files":1,"discussion_records":13,"index_exists":true,"parse_error":null}` |
| github_releases | pass | `{"releases":8,"rows":[{"tag":"mirror-post-recovery-20270102-013652","name":"wifiphisher 事后恢复归档 20270102-013652","draft":false,"prerelease":false,"published_at":"2027-01-02T01:37:12Z","asset_count":4,"asset_bytes":69760690,"assets":"RELEASE-NOTES-20270102-013652.md; SHA256SUMS-20270102-013652.txt; wifiphisher-post-recovery-20270102-013652.tar.gz; wifiphisher-post-recovery-commits-20270102-013652.bundle","url":"https://github.com/Xihuan520/wifiphisher/releases/tag/mirror-post-recovery-20270102-...` |
| thread_rate_limit_repair | pass | `{"unresolved_thread_endpoints":0,"parse_error":null,"finalization_failures_retained":207}` |

## 未执行的高风险运行测试

本次没有启动伪造热点、发送无线帧、操作网卡、抓取第三方流量、调用手机或电脑远程控制，也没有创建或修改系统分区。原因是这些操作需要明确授权的隔离环境、硬件和网络，且可能影响真实第三方网络或涉及隐私凭据。

## 数据产物

- `json-inventory.csv`：全部元数据 JSON 的大小、类型和解析错误。
- `pr-patch-coverage.csv`：当前 PR 补丁文件、大小和 SHA256。
- `recovered-git-attachments.csv`：Git 历史恢复附件的存在性和哈希。
- `attachment-file-inventory.csv`：非 JSON 附件清单。
- `release-inventory.csv`：GitHub Release 与资产统计。
