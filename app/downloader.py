"""模型下载器：断点续传 + 镜像回退 + 进度回调。支持 tar.bz2 模型包解压。"""
import os, tarfile, urllib.request, urllib.error


def download(urls, dest, progress=None):
    """progress(done_bytes, total_bytes, url)；成功返回 dest，失败抛异常。"""
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    part = dest + ".part"
    last_err = None
    for url in urls:
        try:
            _download_one(url, part, progress)
            os.replace(part, dest)
            return dest
        except Exception as e:  # 换镜像继续（.part 保留续传）
            last_err = e
            if progress:
                progress(-1, -1, f"{url} 失败（{e}），换镜像…")
    raise RuntimeError(f"模型下载失败：{last_err}")


def download_archive(urls, members=None, progress=None, prefix=None,
                     dest_dir=None, skip=()):
    """下载 tar.bz2 模型包并解压。两种模式：

    members{包内路径: 目标路径} 只解指定文件（SenseVoice）；
    prefix+dest_dir 解包内 prefix 下全部文件到 dest_dir（skip 子串跳过，
    如 test_wavs），Fun-ASR-Nano/Parakeet 用。断点续传/镜像回退同
    download；解压后删包。
    """
    if prefix:
        base_dir = os.path.dirname(dest_dir)
        archive = os.path.join(base_dir, os.path.basename(dest_dir) + ".tar.bz2")
        first_dest = dest_dir
    else:
        first_dest = next(iter(members.values()))
        archive = os.path.join(os.path.dirname(os.path.dirname(first_dest)),
                               "sensevoice.tar.bz2")
    download(urls, archive, progress)
    try:
        if progress:
            progress(-1, -1, "下载完成，解压模型中…")
        with tarfile.open(archive, "r:bz2") as tar:
            if prefix:
                found = 0
                for m in tar.getmembers():
                    if not m.isfile() or not m.name.startswith(prefix):
                        continue
                    rel = m.name[len(prefix):]
                    if not rel or any(k in rel for k in skip):
                        continue
                    # 防路径穿越
                    dest = os.path.normpath(os.path.join(dest_dir, rel))
                    if not dest.startswith(os.path.normpath(dest_dir)):
                        continue
                    src = tar.extractfile(m)
                    if src is None:
                        continue
                    os.makedirs(os.path.dirname(dest), exist_ok=True)
                    tmp = dest + ".tmp"
                    with open(tmp, "wb") as f:
                        while True:
                            chunk = src.read(1024 * 256)
                            if not chunk:
                                break
                            f.write(chunk)
                    os.replace(tmp, dest)
                    found += 1
                if not found:
                    raise RuntimeError(f"模型包里没有 {prefix} 下的文件")
            else:
                for member_name, dest in members.items():
                    src = tar.extractfile(member_name)
                    if src is None:
                        raise RuntimeError(f"模型包里缺文件：{member_name}")
                    os.makedirs(os.path.dirname(dest), exist_ok=True)
                    tmp = dest + ".tmp"
                    with open(tmp, "wb") as f:
                        while True:
                            chunk = src.read(1024 * 256)
                            if not chunk:
                                break
                            f.write(chunk)
                    os.replace(tmp, dest)
    finally:
        try:
            os.remove(archive)
        except Exception:
            pass
    return first_dest


def _download_one(url, part, progress):
    done = os.path.getsize(part) if os.path.exists(part) else 0
    headers = {"User-Agent": "RealtimeSubtitle/0.5"}
    if done:
        headers["Range"] = f"bytes={done}-"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=60) as r:
        if done and r.status != 206:  # 服务器不支持续传，从头来
            done = 0
            mode = "wb"
        else:
            mode = "ab"
        total = done + int(r.headers.get("Content-Length") or 0)
        with open(part, mode) as f:
            while True:
                chunk = r.read(1024 * 256)
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total, url)
    if total and done < total:
        raise RuntimeError(f"下载不完整 {done}/{total}")
