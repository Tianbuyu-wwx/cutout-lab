"""Read-only guard for the next stable GitHub Release. Requires GitHub CLI."""
import argparse
import json
from pathlib import Path
import re
import subprocess
from urllib.request import Request, urlopen

REPO = "Tianbuyu-wwx/cutout-lab"
NOTES = Path(__file__).resolve().parents[1] / "docs" / "更新说明.md"
TAG = r"v(?:0|[1-9]\d*)(?:\.(?:0|[1-9]\d*)){2}"


def version(tag):
    if not re.fullmatch(TAG, tag):
        raise ValueError(f"稳定版标签无效 {tag}")
    return tuple(map(int, tag[1:].split(".")))


def check(stage, target, notes, releases, latest, first):
    wanted = version(target)
    stable = [r for r in releases if not r["draft"] and not r["prerelease"]]
    published = {version(r["tag_name"]): r for r in stable}
    if not published or len(published) != len(stable):
        raise ValueError("稳定版列表为空或标签重复")
    newest = max(published)
    if not (first == latest == published[newest]["tag_name"]):
        raise ValueError(f"公开页首项 {first}、Latest {latest} 和最高稳定版不一致")
    drafts = [r["tag_name"] for r in releases if r["draft"] and not r["prerelease"]]
    if drafts and (stage != "before" or drafts != [target]):
        raise ValueError(f"有其他稳定版草稿待检查 {drafts}")
    planned = [version(tag) for tag in re.findall(r"^## (" + TAG + r")\s", notes, re.M)]
    if wanted not in planned or planned != sorted(set(planned), reverse=True):
        raise ValueError("请核对更新说明中的目标版本、重复条目及倒序排列")
    if stage == "before":
        pending = sorted(v for v in planned if v > newest)
        if not pending or wanted != pending[0]:
            raise ValueError(f"请按从旧到新的顺序逐版上传，当前最高版本为 {latest}")
    elif stage == "after":
        if wanted != newest or published[newest]["published_at"] != max(
                r["published_at"] for r in stable):
            raise ValueError("目标版本必须是最后发布的最高稳定版")
        previous = max((v for v in published if v < newest), default=None)
        if previous and any(previous < v < wanted for v in planned):
            raise ValueError("更新说明中有跳过的版本")
    else:
        raise ValueError("未知检查阶段")


def github(path, *args):
    data = subprocess.check_output(["gh", "api", "--hostname", "github.com",
                                    f"repos/{REPO}/{path}", *args], timeout=90)
    return json.loads(data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("before", "after"))
    parser.add_argument("tag")
    args = parser.parse_args()
    pages = github("releases?per_page=100", "--paginate", "--slurp")
    releases = [r for page in pages for r in page]
    latest = github("releases/latest")["tag_name"]
    request = Request(f"https://github.com/{REPO}/releases",
                      headers={"User-Agent": "CutoutLab-release-check", "Cache-Control": "no-cache"})
    with urlopen(request, timeout=45) as response:
        html = response.read().decode("utf-8")
    match = re.search(r'href="/' + re.escape(REPO) + r'/releases/tag/([^"]+)"', html)
    if not match:
        raise SystemExit("无法读取公开发行页首项，请复查页面")
    try:
        check(args.stage, args.tag, NOTES.read_text("utf-8"), releases, latest, match[1])
    except ValueError as error:
        raise SystemExit(str(error)) from error
    print(f"PASS {args.stage} {args.tag}  Latest {latest}  首项 {match[1]}")


if __name__ == "__main__":
    main()
