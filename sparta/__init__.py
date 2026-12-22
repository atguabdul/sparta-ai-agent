"""sparta — a supervised LLM red-team agent for authorized chatbot testing.

Target-agnostic: point it at any chat/LLM endpoint through an adapter, and it
generates adversarial prompts, lets a human approve them, sends them within an
authorized engagement's limits, scores them with a rule check plus an
independent LLM judge, and produces checksummed evidence with optional HMAC.
"""

__version__ = "1.0.0"
