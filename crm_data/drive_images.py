"""Product pictures kept on Google Drive."""
import re

_FILE_LINK = re.compile(
    r"https?://(?:drive|docs)\.google\.com/(?:u/\d+/)?"
    r"(?:file/(?:u/\d+/)?d/|(?:open|uc|thumbnail)\?(?:[^#\s]*&)?id=)"
    r"([A-Za-z0-9_-]{10,128})(?![A-Za-z0-9_%-])",
    re.IGNORECASE,
)


def drive_file_id(url) -> str:
    match = _FILE_LINK.match(str(url or "").strip())
    return match[1] if match else ""


def picture_url(url) -> str:
    """A link the browser can draw. A Drive share link opens a page, not the picture."""
    text = str(url or "").strip()
    file_id = drive_file_id(text)
    if not file_id or "/thumbnail?" in text:
        return text
    return f"https://drive.google.com/thumbnail?id={file_id}&sz=w500"
