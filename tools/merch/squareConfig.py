"""
Square config definition. Needed to be a separate file due to import issues upon load.
"""
import dataclasses

@dataclasses.dataclass
class SquareConfig:
    clientId: str
    clientSecret: str