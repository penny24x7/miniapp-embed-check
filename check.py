#!/usr/bin/env python3
"""Mini App embed check: will this URL render as a Farcaster / Base App mini app card?

Usage: python3 check.py URL [URL ...]      (or --json for machine output)
Stdlib only. Fetches raw HTML like a crawler (no JavaScript) and checks:
  - <meta name="fc:miniapp"> (or legacy fc:frame) JSON: version, imageUrl (3:2),
    button.title <= 32, action.type, action.name
  - the embed image actually downloads and is 3:2
  - /.well-known/farcaster.json: required fields, name <= 32,
    iconUrl 1024x1024 PNG without alpha, accountAssociation domain matches host
Rules: https://miniapps.farcaster.xyz/docs/specification
"!" = will break, "~" = worth fixing. Exit 1 if any "!".
"""
import base64, html as htmllib, json, os, re, struct, sys, urllib.error, urllib.request
from urllib.parse import urljoin, urlparse

UA = "Mozilla/5.0 (compatible; penny-miniapp-check/1.0; +https://github.com/penny24x7)"
ACTIONS = {"launch_frame", "launch_miniapp", "view_token"}


def fetch(url, limit=800_000, hops=5):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.geturl(), r.status, r.headers.get("content-type", ""), r.read(limit)
    except urllib.error.HTTPError as e:
        if e.code in (301, 302, 307, 308) and hops and e.headers.get("Location"):
            return fetch(urljoin(url, e.headers["Location"]), limit, hops - 1)
        raise


def meta_tags(html, name):
    """All content values of <meta name|property=name>, any attribute order/quotes."""
    out = []
    for tag in re.findall(r"<meta\b[^>]*>", html, re.I | re.S):
        attrs = {k: (a or b) for k, a, b in
                 re.findall(r'([\w:-]+)\s*=\s*(?:"([^"]*)"|\'([^\']*)\')', tag)}
        attrs = {k.lower(): v for k, v in attrs.items()}
        if (attrs.get("name") or attrs.get("property") or "").lower() == name:
            out.append(htmllib.unescape(attrs.get("content", "")))
    return out


def image_info(b):
    """(width, height, kind, has_alpha) from leading bytes, or None."""
    if b[:8] == b"\x89PNG\r\n\x1a\n" and len(b) >= 26:
        w, h = struct.unpack(">II", b[16:24])
        ctype = b[25]
        alpha = ctype in (4, 6) or b"tRNS" in b[:4096]
        return w, h, "png", alpha
    if b[:6] in (b"GIF87a", b"GIF89a"):
        w, h = struct.unpack("<HH", b[6:10]); return w, h, "gif", None
    if b[:4] == b"RIFF" and b[8:12] == b"WEBP":
        c = b[12:16]
        if c == b"VP8 ":
            w, h = struct.unpack("<HH", b[26:30]); return w & 0x3FFF, h & 0x3FFF, "webp", None
        if c == b"VP8L":
            n = int.from_bytes(b[21:25], "little")
            return (n & 0x3FFF) + 1, ((n >> 14) & 0x3FFF) + 1, "webp", None
        if c == b"VP8X":
            return int.from_bytes(b[24:27], "little") + 1, int.from_bytes(b[27:30], "little") + 1, "webp", None
    if b[:2] == b"\xff\xd8":
        i = 2
        while i + 9 < len(b):
            if b[i] != 0xFF:
                i += 1; continue
            m = b[i + 1]
            if m in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                h, w = struct.unpack(">HH", b[i + 5:i + 9]); return w, h, "jpeg", False
            i += 2 + struct.unpack(">H", b[i + 2:i + 4])[0]
    if b.lstrip()[:5] in (b"<svg ", b"<?xml"):
        return None, None, "svg", None
    return None


def get_image(url, base):
    try:
        _, st, ct, b = fetch(urljoin(base, url), limit=300_000)
        return image_info(b), ct
    except Exception as e:  # noqa
        return "error: %s" % str(e)[:60], ""


def ratio_ok(w, h, target, tol=0.02):
    return w and h and abs(w / h - target) / target <= tol


def b64json(s):
    s = s + "=" * (-len(s) % 4)
    return json.loads(base64.urlsafe_b64decode(s.encode()).decode())


def check(url):
    issues, info = [], {}
    try:
        final, st, ct, raw = fetch(url)
    except Exception as e:
        return {"url": url, "issues": ["! page did not load (%s)" % str(e)[:80]], "info": info}
    html = raw.decode("utf-8", "replace")
    host = urlparse(final).hostname or ""
    embeds = meta_tags(html, "fc:miniapp")
    tag = "fc:miniapp"
    if not embeds:
        embeds, tag = meta_tags(html, "fc:frame"), "fc:frame"
    info["embed_tag"] = tag if embeds else None
    if not embeds:
        issues.append("! no fc:miniapp (or fc:frame) meta tag in raw HTML - link shows as a plain link, no launch button")
    else:
        if tag == "fc:frame":
            issues.append("~ only legacy fc:frame tag; add fc:miniapp (same JSON)")
        try:
            e = json.loads(embeds[0])
        except Exception:
            e = None
            issues.append("! %s content is not valid JSON" % tag)
        if isinstance(e, dict):
            if str(e.get("version")) not in ("1", "next"):
                issues.append('! embed version is %r, must be "1"' % e.get("version"))
            img = e.get("imageUrl")
            btn = e.get("button") or {}
            act = btn.get("action") or {}
            if not img:
                issues.append("! embed has no imageUrl")
            else:
                if len(img) > 1024:
                    issues.append("! imageUrl longer than 1024 chars")
                r, ict = get_image(img, final)
                if isinstance(r, str):
                    issues.append("! embed image did not download (%s)" % r)
                elif r is None:
                    issues.append("! embed image is not a readable image (%s)" % (ict or "unknown type"))
                else:
                    w, h, kind, _ = r
                    info["embed_image"] = "%sx%s %s" % (w, h, kind)
                    if kind == "svg":
                        issues.append("! embed image is SVG; use PNG/JPEG")
                    elif not ratio_ok(w, h, 1.5):
                        issues.append("! embed image is %sx%s (%.2f:1), spec requires 3:2 - it gets cropped or letterboxed" % (w, h, w / h))
            t = btn.get("title")
            if not t:
                issues.append("! embed button.title missing")
            elif len(t) > 32:
                issues.append("! button.title is %d chars (max 32)" % len(t))
            if act.get("type") not in ACTIONS:
                issues.append("! button.action.type is %r" % act.get("type"))
            if not act.get("name"):
                issues.append("~ button.action.name missing")
            sp = act.get("splashImageUrl")
            if sp:
                r, _ = get_image(sp, final)
                if isinstance(r, tuple) and (r[0], r[1]) != (200, 200):
                    issues.append("~ splash image is %sx%s, spec says 200x200" % (r[0], r[1]))
    # manifest
    murl = "https://%s/.well-known/farcaster.json" % host
    try:
        _, st, ct, mraw = fetch(murl, limit=200_000)
        m = json.loads(mraw.decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        m = None; issues.append("! /.well-known/farcaster.json returns HTTP %s - app can't be added/listed" % e.code)
    except Exception as e:
        m = None; issues.append("! /.well-known/farcaster.json missing or not JSON")
    if isinstance(m, dict):
        app = m.get("miniapp") or m.get("frame")
        if not app:
            issues.append("! manifest has no miniapp (or frame) object")
            app = {}
        elif "miniapp" not in m:
            issues.append("~ manifest uses legacy key 'frame'; add 'miniapp'")
        for f in ("version", "name", "homeUrl", "iconUrl"):
            if not app.get(f):
                issues.append("! manifest %s missing" % f)
        if app.get("name") and len(app["name"]) > 32:
            issues.append("! manifest name is %d chars (max 32)" % len(app["name"]))
        for f, mx in (("subtitle", 30), ("tagline", 30), ("ogTitle", 30), ("description", 170), ("ogDescription", 100)):
            if isinstance(app.get(f), str) and len(app[f]) > mx:
                issues.append("~ manifest %s is %d chars (max %d)" % (f, len(app[f]), mx))
        tags = app.get("tags") or []
        bad = [t for t in tags if not re.fullmatch(r"[a-z0-9-]{1,20}", str(t))]
        if len(tags) > 5 or bad:
            issues.append("~ manifest tags: max 5, lowercase, no spaces (bad: %s)" % ", ".join(map(str, bad[:3])))
        if app.get("iconUrl"):
            r, _ = get_image(app["iconUrl"], murl)
            if isinstance(r, tuple):
                w, h, kind, alpha = r
                info["icon"] = "%sx%s %s" % (w, h, kind)
                if kind != "png":
                    issues.append("~ icon is %s; spec says PNG" % kind)
                if (w, h) != (1024, 1024):
                    issues.append("~ icon is %sx%s; spec says 1024x1024" % (w, h))
                if alpha:
                    issues.append("~ icon PNG has an alpha channel; spec says no alpha")
            elif isinstance(r, str):
                issues.append("! iconUrl did not download (%s)" % r[7:])
            else:
                issues.append("! iconUrl is not a PNG/JPEG/WebP image (%s)" % (_ or "unknown type"))
        aa = m.get("accountAssociation") or {}
        if not all(aa.get(k) for k in ("header", "payload", "signature")):
            issues.append("! accountAssociation incomplete (header/payload/signature) - not verified to a Farcaster account")
        else:
            try:
                dom = b64json(aa["payload"]).get("domain")
                info["signed_domain"] = dom
                if dom != host:
                    issues.append("! accountAssociation is signed for %r but served from %r" % (dom, host))
            except Exception:
                issues.append("! accountAssociation payload is not base64 JSON")
    return {"url": url, "final": final, "issues": issues, "info": info}


def main(argv):
    as_json = "--json" in argv
    urls = [a for a in argv if not a.startswith("--")]
    results, bad = [], 0
    for u in urls:
        r = check(u)
        results.append(r)
        bad += any(i.startswith("!") for i in r["issues"])
        if not as_json:
            print("\n" + u)
            for k, v in r["info"].items():
                print("   %s: %s" % (k, v))
            for i in r["issues"] or ["ok - embed and manifest look valid"]:
                print("   " + i)
    if as_json:
        print(json.dumps(results, indent=1))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as f:
            f.write("## Mini App embed check\n\n| URL | result |\n|---|---|\n")
            for r in results:
                txt = "<br>".join(htmllib.escape(i) for i in r["issues"]) or "ok"
                f.write("| %s | %s |\n" % (r["url"], txt))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
