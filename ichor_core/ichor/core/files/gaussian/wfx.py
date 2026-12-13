from math import isfinite
from pathlib import Path
from shutil import copymode
from tempfile import NamedTemporaryFile
from typing import Dict, Union

from ichor.core.atoms import Atom, Atoms
from ichor.core.common.constants import type2nuclear_charge
from ichor.core.common.units import AtomicDistance
from ichor.core.files.file import FileContents, ReadFile
from ichor.core.files.file_data import HasAtoms, HasData

nuclear_charge_to_type = {v: k for k, v in type2nuclear_charge.items()}


class MolecularOrbital:
    def __init__(
        self,
        index: int,
        eigen_value: float,
        occupation_number: float,
        energy: float,
        primitives: list,
    ):
        self.index = index
        self.eigen_value = eigen_value
        self.occupation_number = occupation_number
        self.energy = energy
        self.primitives = primitives


class WFX(HasAtoms, HasData, ReadFile):
    """Read geometry in Bohr and wavefunction metadata from an AIM WFX file."""

    _filetype = ".wfx"
    _energy = "energy = t + vne + vee + vnn"
    _virial = "virial ratio (-v/t)"
    _metadata = {
        "title",
        "model",
        "number of nuclei",
        "number of primitives",
        "number of occupied molecular orbitals",
        "atomic numbers",
        "nuclear cartesian coordinates",
        _energy,
        _virial,
    }

    def __init__(self, path: Union[Path, str], method: str = None):
        super().__init__(path)
        self.method = method or FileContents
        self.atoms = FileContents
        self.title = FileContents
        self.n_orbitals = FileContents
        self.n_primitives = FileContents
        self.n_nuclei = FileContents
        self.total_energy = FileContents
        self.virial_ratio = FileContents

    def _read_metadata(self):
        # WFX tags can contain spaces and are not XML element names.
        sections = {}
        stack = []
        lines = None
        with self.path.open(encoding="utf-8", errors="surrogateescape") as stream:
            for line in stream:
                line = line.strip()
                if line.startswith("</") and line.endswith(">"):
                    tag = line[2:-1].casefold()
                    if not stack or stack.pop() != tag:
                        raise ValueError(f"Mismatched WFX section in {self.path}")
                    if not stack and lines is not None:
                        if lines or tag not in sections:
                            sections[tag] = " ".join(lines)
                        lines = None
                elif line.startswith("<") and line.endswith(">"):
                    tag = line[1:-1].casefold()
                    stack.append(tag)
                    if len(stack) == 1 and tag in self._metadata:
                        if tag != "model" and tag in sections:
                            raise ValueError(
                                f"Repeated WFX section <{tag}> in {self.path}"
                            )
                        lines = []
                elif len(stack) == 1 and lines is not None and line:
                    lines.append(line)
        if stack:
            raise ValueError(f"Unclosed WFX section in {self.path}: {stack[-1]}")
        return sections

    @staticmethod
    def _float(value):
        number = float(value.replace("D", "E").replace("d", "e"))
        if not isfinite(number):
            raise ValueError(f"Invalid WFX number: {value}")
        return number

    def _read_file(self):
        sections = self._read_metadata()
        try:
            n_nuclei = int(sections["number of nuclei"])
            n_primitives = int(sections["number of primitives"])
            n_orbitals = int(sections["number of occupied molecular orbitals"])
            atomic_numbers = sections["atomic numbers"].split()
            coordinates = sections["nuclear cartesian coordinates"].split()
            if (
                min(n_nuclei, n_primitives, n_orbitals) < 1
                or len(atomic_numbers) != n_nuclei
                or len(coordinates) != 3 * n_nuclei
            ):
                raise ValueError("Nuclear counts and coordinates disagree")
            atoms = Atoms()
            for index, atomic_number in enumerate(atomic_numbers):
                xyz = map(self._float, coordinates[3 * index : 3 * index + 3])
                atoms.append(
                    Atom(
                        nuclear_charge_to_type[int(atomic_number)],
                        *xyz,
                        units=AtomicDistance.Bohr,
                    )
                )
            total_energy = self._float(sections[self._energy])
            virial_ratio = self._float(sections[self._virial])
        except (KeyError, ValueError) as exc:
            raise ValueError(f"Invalid WFX metadata in {self.path}: {exc}") from exc

        self.n_nuclei = n_nuclei
        self.n_primitives = n_primitives
        self.n_orbitals = n_orbitals
        self.atoms = atoms
        self.total_energy = total_energy
        self.virial_ratio = virial_ratio
        self.title = sections.get("title", "")
        self.method = self.method or sections.get("model") or None

    @property
    def raw_data(self) -> Dict[str, float]:
        return {"energy": self.total_energy, "virial_ratio": self.virial_ratio}

    @property
    def properties(self) -> Dict[str, float]:
        return self.raw_data

    def write_method(self, path: Path = None):
        """Write one Model section after the title, leaving HF files unchanged."""
        method = self.method
        if not method or not method.strip():
            raise ValueError("Expected a WFX method on one line")
        method = method.strip()
        if method.upper() == "HF":
            return

        path = Path(path) if path is not None else self.path
        temporary_path = None
        try:
            with path.open("rb") as source, NamedTemporaryFile(
                dir=path.parent, delete=False
            ) as target:
                temporary_path = Path(target.name)
                in_model = False
                written = False
                for line in source:
                    tag = line.strip().lower()
                    if in_model:
                        if tag == b"</model>":
                            in_model = False
                        elif tag.startswith(b"<"):
                            raise ValueError(f"Malformed Model section in {path}")
                        continue
                    if tag == b"<model>":
                        in_model = True
                        continue
                    target.write(line)
                    if tag == b"</title>" and not written:
                        newline = b"\r\n" if line.endswith(b"\r\n") else b"\n"
                        if not line.endswith(b"\n"):
                            target.write(newline)
                        target.write(
                            newline.join(
                                [b"<Model>", method.encode("ascii"), b"</Model>", b""]
                            )
                        )
                        written = True
                if in_model or not written:
                    raise ValueError(f"Unclosed Model or missing </Title> in {path}")
            copymode(path, temporary_path)
            temporary_path.replace(path)
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)
