"""A polite, resumable connector for the Post Office Horizon IT Inquiry evidence archive.

Modelled on how an enterprise content connector (Microsoft Graph, Kendra) pulls a
SharePoint library: a flat content store keyed by stable item ID, rich metadata
alongside it, derived views generated from that metadata, and incremental re-sync.
"""

__version__ = "1.0.0"
