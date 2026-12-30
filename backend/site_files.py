"""Files inside a site's folder.

The site's own code can write there, so it can plant a link to any path on the
host. The panel works in the same folder as root and must not follow one out.
"""
import os


def inside(root, *parts):
    """The real path of ``parts`` under ``root``. Raises ``ValueError`` when a
    link leads out of the site's folder."""
    root = os.path.realpath(root)
    path = os.path.realpath(os.path.join(root, *parts))
    if os.path.commonpath([root, path]) != root:
        raise ValueError(f"{'/'.join(parts)} is a link that leads out of the site's folder")
    return path
