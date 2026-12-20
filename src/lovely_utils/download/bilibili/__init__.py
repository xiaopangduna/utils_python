"""Bilibili download adapter."""

from .downloader import BilibiliDownloader
from .urls import bilibili_page_index, is_bilibili_url

__all__ = ["BilibiliDownloader", "bilibili_page_index", "is_bilibili_url"]
