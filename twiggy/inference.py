"""Serialize CPU-heavy local model work to remain within free-tier memory limits."""
import threading
slot=threading.Lock()
