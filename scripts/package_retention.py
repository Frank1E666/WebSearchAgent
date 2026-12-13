"""Make a local, allowlisted research review kit. Never include an experiment cache or credentials."""
import argparse
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

from replay_retention import ROOT, BASE, REVS, snapshot, sha
from verify_retention import read, verify_manifest


def build(target):
    verify_manifest()
    index = read(ROOT/BASE/"evidence_bundle/index.json")
    extra = [BASE/p for p in ("manifest.json", "evidence_bundle/index.json", "findings.md",
                              "reproduce.md", "interview.md")]
    with ZipFile(target, "x", compression=ZIP_DEFLATED) as kit:
        for name in sorted(index["artifacts"]):
            kit.write(ROOT/name, name)
        for p in extra:
            kit.write(ROOT/p, p)
        for stage in REVS:
            archive = ROOT/"frozen"/(stage+".zip")
            data = archive.read_bytes() if archive.exists() else snapshot(stage)
            with ZipFile(BytesIO(data)) as src:
                files = {p: sha(src.read(p)) for p in src.namelist() if not p.endswith("/")}
                if files != index["snapshots"][stage]["files"]:
                    raise ValueError("Wrong Git snapshot for "+stage)
            kit.writestr("frozen/"+stage+".zip", data)
        kit.write(ROOT/BASE/"overview.html", "01-overview.html")
        kit.writestr("02-workbench.cmd", '@echo off\r\ncd /d "%~dp0"\r\npython -B -S -X utf8 -m research serve --port 0 --open\r\npause\r\n')
        kit.writestr("03-verify.cmd", '@echo off\r\ncd /d "%~dp0"\r\npython -B -S -X utf8 scripts\\verify_retention.py\r\npause\r\n')
        kit.writestr("README.md", """# WebSearchAgent · Research V1.3

完整解压后打开 [01-overview.html](01-overview.html)。页面自带数字、逐题坐标和退步案例，无需账号或联网。

在 Windows 上安装 Python 3.10 或更高版本后，双击 02-workbench.cmd 打开本地研究工作台，按 Ctrl+C 关闭。双击 03-verify.cmd 检查归档。其他系统使用下方命令。

~~~sh
python -B -S -X utf8 -m research serve --port 0 --open
python -B -S -X utf8 scripts/verify_retention.py
python -B -S -X utf8 -m unittest discover -s tests -p "test_research*.py"
~~~

[核对数字与局限](docs/research-v1/retention/findings.md) · [复现实验](docs/research-v1/retention/reproduce.md) · [案例与原理](docs/research-v1/retention/interview.md)

本包为摘录实验的最小可运行子集，含本地 Python 文档和两份冻结代码快照。21 项配套测试可单独运行。475 项是整仓的软件回归记录。开发集和留出集的外部原文未打包。仅在按照复现说明主动下载固定公开文件时需要联网。默认离线，不需要 API 密钥。盲评选择和粘贴资料会保存在本机 artifacts 目录，请勿分享运行后的文件夹。
""")
    with ZipFile(target) as kit:
        if kit.testzip() is not None:
            raise ValueError("ZIP check failed")
        print("Packaged", len(kit.namelist()), "entries in", target)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("target")
    build(p.parse_args().target)
