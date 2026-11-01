"""Swarm: specialist weight strategies with shadow track records, combined by an allocator."""
from sandbox.swarm.allocators import ALLOCATORS, Allocator, EqualAllocator, MomentumAllocator
from sandbox.swarm.claude import ClaudeAllocator
from sandbox.swarm.describe import DESCRIPTIONS, describe
from sandbox.swarm.shadow import ShadowBook, SpecialistReport
from sandbox.swarm.swarm import DEFAULT_SPECIALISTS, Swarm, build_swarm

__all__ = [
    "ALLOCATORS", "DEFAULT_SPECIALISTS", "DESCRIPTIONS", "Allocator", "ClaudeAllocator", "EqualAllocator",
    "MomentumAllocator",
    "ShadowBook", "SpecialistReport", "Swarm", "build_swarm", "describe",
]
