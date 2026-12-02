# P16 逐题回执

- [summary.json](summary.json) 按组报告计划、实际运行、通过、错误、待核对与全分母统计。
- [environment.json](environment.json) 记录生产文件与评测工具哈希、实际配置和数据隔离方式。[inventory.json](inventory.json) 记录每条压缩流的校验值。
- gzip JSONL 每行是一个独立 case。可用 gzip -dc agent.jsonl.gz 查看，rag、discovery 和 scheduler 同理。started 流只记录已启动 ID，独立于终态回执。
- scheduler-wall 和 scheduler-real 分别保存实际等待时间与真实模型补充。discovery-integration 保存 10 条独立 Worker 集成烟测。它们分开统计。
- invalid-harness 前缀保留已判无效的原始轮次。请根据 summary.json 的 replacement_run 查阅正式计分。
- [failures.md](failures.md) 索引失败、错误和待核对条目。人工审核使用 [review_queue.md](review_queue.md)、压缩结构化队列及 [review_template.json](review_template.json)。D 的候选对齐队列单列。
- [smoke.json](smoke.json) 记录冒烟覆盖与结果。[regression.json](regression.json) 记录代码回归检查。
