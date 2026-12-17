# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A stand-in GCS client for a bucket with object versioning on."""

from __future__ import annotations


class VersionedBlob:
    """One generation of an object, as a versioned listing returns it."""

    def __init__(self, store: VersionedGcsClient, name: str, generation: int) -> None:
        self._store = store
        self.name = name
        self.generation = generation

    def delete(self) -> None:
        self._store.delete_generation(self.name, self.generation)


class VersionedGcsClient:
    """A versioned bucket: an overwrite or a delete keeps the old generation."""

    def __init__(self) -> None:
        self.generations: dict[str, list[int]] = {}
        self.raise_on_delete: Exception | None = None

    def write(self, name: str, *generations: int) -> None:
        self.generations.setdefault(name, []).extend(generations)

    def delete_generation(self, name: str, generation: int) -> None:
        if self.raise_on_delete is not None:
            raise self.raise_on_delete
        self.generations[name].remove(generation)

    def list_blobs(
        self, bucket_name: str, prefix: str = "", versions: bool = False
    ) -> list[VersionedBlob]:
        return [
            VersionedBlob(self, name, gen)
            for name, gens in self.generations.items()
            if name.startswith(prefix)
            for gen in (gens if versions else gens[-1:])
        ]
