"""The optional dashboard background picture: the installer's last question of step 4 (R-INS-107 to R-INS-110)."""
import os

from .install_files import BACKGROUNDS
from .install_ui import ask, say


def installed_picture(app, previous):
    """R-INS-107: the first of the five names that is a file, in the live app, else in `app.prev`; its name or None."""
    for folder in (app, previous):
        if folder:
            for name in BACKGROUNDS:
                if os.path.isfile(os.path.join(folder, name)):
                    return name
    return None


def image_extension(head):
    """R-INS-109: the extension an image signature gives, or None."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if head.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp"
    return None


def check_image(answer):
    """R-INS-109: (path, extension) for an acceptable answer; raises ValueError(reason) otherwise."""
    path = os.path.abspath(os.path.expanduser(answer))
    if not os.path.isfile(path):
        raise ValueError("no file at '%s'" % answer)
    try:
        with open(path, "rb") as f:
            head = f.read(12)
    except OSError:
        raise ValueError("cannot read '%s'" % answer)
    ext = image_extension(head)
    if ext is None:
        raise ValueError("'%s' is not a PNG, JPEG, WebP or GIF image" % answer)
    return path, ext


def _failed(ctx, verb, path, exc):
    say("Background image: could not %s %s: %s" % (verb, path, exc))
    ctx.note("The dashboard background image was not changed as asked: could not %s %s" % (verb, path))


def remove_backgrounds(ctx):
    """Remove every `background.*` of the five names from the live app; True when none failed."""
    ok = True
    for name in BACKGROUNDS:
        path = os.path.join(ctx.app, name)
        if os.path.lexists(path):
            try:
                os.unlink(path)
            except OSError as exc:
                _failed(ctx, "remove", path, exc)
                ok = False
    return ok


def apply_picture(ctx, source, ext, shown):
    """R-INS-110: replace the live app's picture by a regular-file copy of `source`."""
    dest = os.path.join(ctx.app, "background" + ext)
    try:
        with open(source, "rb") as f:
            data = f.read()                  # read first: the answer may name the picture being replaced
    except OSError as exc:
        _failed(ctx, "copy", source, exc)
        return
    remove_backgrounds(ctx)
    try:
        with open(dest, "wb") as f:
            f.write(data)
    except OSError as exc:
        _failed(ctx, "copy", dest, exc)
        return
    say("Background image: copied %s to %s" % (os.path.basename(shown), dest))


def ask_background(ctx, previous):
    """R-INS-107 to R-INS-110: ask about the picture (not with --yes) and apply the answer."""
    if ctx.yes:
        return
    name = installed_picture(ctx.app, previous)
    if name:
        say("Background image: %s is installed." % name)
        prompt = "Background image (a path to change it, none to remove it, blank to keep it) [keep] "
    else:
        prompt = "Background image for the dashboard (a PNG, JPEG, WebP or GIF file; blank for none) [] "
    while True:
        answer = ask(prompt)
        if answer == "":
            return
        if answer.lower() == "none":
            if name:
                if remove_backgrounds(ctx):
                    say("Background image: removed")
                ctx.drop_previous_background = True
            return
        try:
            source, ext = check_image(answer)
        except ValueError as exc:
            say("That doesn't look right (%s). Try again." % exc)
            continue
        apply_picture(ctx, source, ext, answer)
        return
