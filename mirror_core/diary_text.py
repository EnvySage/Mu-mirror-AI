"""Text-only projection of a diary for inference."""

import re


_DIARY_IMAGE = re.compile(r"!\[[^\]\\\r\n]{0,120}\]\(vault:([1-9][0-9]{0,18})\)")
_MAX_ASSET_ID = "9223372036854775807"


def strip_diary_images(text: str) -> str:
    """Remove internal image tokens and their alt text while preserving the surrounding text."""
    return _DIARY_IMAGE.sub(
        lambda match: "" if len(match[1]) < len(_MAX_ASSET_ID) or match[1] <= _MAX_ASSET_ID else match[0],
        text,
    )
