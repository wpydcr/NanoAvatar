"""Python SDK defaults for the bundled avatar."""
import os

VERSION = "0.9.5"
API_KEY = os.getenv("AVATAR_API_KEY", "").strip()
AVATAR_ID = os.getenv("AVATAR_ID") or "sha256:e565bd5f0ba324614749d2826c1b12eef5aa2d946fad8c73bfee4ea3d63620c6"
AVATAR_NAME = "presenter_12328b_pingpong"
