"""真实计算合成信号恢复指标，并以原子 JSON 文件报告实验进度。"""

import argparse
import json
import math
import os
import re
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path


def publish(directory, job_id, status, result=None):
    """同目录原子发布，读者始终读取完整的旧版或新版状态。"""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", job_id):
        raise ValueError("Invalid job ID")
    record = {"job_id": job_id, "status": status, "updated_at": datetime.now(UTC).isoformat()}
    if result is not None:
        record["result"] = result
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=directory, delete=False
    ) as stream:
        temp = Path(stream.name)
        try:
            json.dump(record, stream, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(temp, directory / f"{job_id}.json")
        finally:
            temp.unlink(missing_ok=True)


def experiment(seconds):
    """在确定性合成信号上比较去噪前后的 PSNR，等待窗口持续做实际计算。"""
    size = 32_768
    clean = [0.5 + 0.3 * math.sin(index / 95) for index in range(size)]
    dirty = [value + 0.1 * math.cos(index * 3.17) for index, value in enumerate(clean)]
    started = time.monotonic()
    iterations = 0
    while True:
        error = sum(
            ((dirty[index - 1] + dirty[index] + dirty[index + 1]) / 3 - clean[index]) ** 2
            for index in range(1, size - 1)
        )
        iterations += 1
        if time.monotonic() - started >= seconds:
            break
    input_error = sum(
        (left - right) ** 2 for left, right in zip(clean[1:-1], dirty[1:-1], strict=True)
    )
    return {
        "metrics": {
            "input_psnr": round(-10 * math.log10(input_error / (size - 2)), 4),
            "output_psnr": round(-10 * math.log10(error / (size - 2)), 4),
            "iterations": iterations,
        },
        "summary": "合成信号三点均值去噪，PSNR 用峰值 1 的均方误差计算。",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job_id")
    parser.add_argument("status_dir", type=Path)
    parser.add_argument("--minimum-seconds", type=float, default=0)
    options = parser.parse_args()
    if not math.isfinite(options.minimum_seconds) or not 0 <= options.minimum_seconds <= 600:
        parser.error("minimum seconds must be between 0 and 600")
    publish(options.status_dir, options.job_id, "RUNNING")
    try:
        result = experiment(options.minimum_seconds)
    except Exception:
        publish(options.status_dir, options.job_id, "FAILED", {"error_code": "COMPUTATION_FAILED"})
        raise
    publish(options.status_dir, options.job_id, "SUCCEEDED", result)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
