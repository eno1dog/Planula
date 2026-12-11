"""Planula — a tool for moving open-weight models over BitTorrent.

Every download founds a reef: fetch models over BitTorrent v2 swarms, verify
them against signed manifests, land them in the tools you already use (HF
cache, Ollama, LM Studio, llama.cpp), and keep seeding by default.

No models and no catalog of record ship here. A catalog is a directory, and
whose catalog you read is your decision.
"""

__version__ = "0.1.0"
