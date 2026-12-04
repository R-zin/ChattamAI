"""Domain models for deterministic Kerala Building Rules compliance checking."""

from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Literal, Optional, Tuple

from pydantic import BaseModel, Field, model_validator


class Jurisdiction(str, Enum):
    """Local authority governing the construction."""

    MUNICIPALITY = "municipality"  # Governed by KMBR 2019
    PANCHAYAT = "panchayat"  # Governed by KPBR 2019


class OccupancyGroup(str, Enum):
    """Occupancy groups of Rule 25 (KPBR / KMBR 2019, as amended in 2025)."""

    A1_RESIDENTIAL = "A1"  # Residential (houses, flats)
    A2_SPECIAL_RESIDENTIAL = "A2"  # Lodging houses, hostels, special residential
    B_EDUCATIONAL = "B"  # Educational
    C_MEDICAL = "C"  # Medical / hospital
    D_ASSEMBLY = "D"  # Assembly (above 200 m² since 2025)
    D1_RECREATIONAL = "D1"  # Recreational constructions (added in 2025)
    E_OFFICE = "E"  # Office (above 200 m² since 2025)
    F_MERCANTILE = "F"  # Mercantile / commercial
    G1_INDUSTRIAL_NON_HAZARDOUS = "G1"  # Industrial-I
    G2_INDUSTRIAL_HAZARDOUS = "G2"  # Industrial-II
    G3_LIVESTOCK = "G3"  # Livestock / poultry farms (added in 2025)
    H_STORAGE = "H"  # Storage
    I_HAZARDOUS = "I"  # Hazardous
    J_MULTIPLEX = "J"  # Multiplex complex


class PanchayatCategory(str, Enum):
    """Village Panchayat category notified under Rule 3(6) (KPBR only)."""

    CATEGORY_I = "I"
    CATEGORY_II = "II"


class OccupancySubtype(str, Enum):
    """Distinctions inside a group that change a rule value."""

    SCHOOL = "school"  # B: up to higher secondary (Table 6), schools / ITIs (Table 10)
    HIGHER_EDUCATION = "higher_education"  # B: others / higher education
    ASSEMBLY_HALL = "assembly_hall"  # D: wedding, community, exhibition halls, convention centres, auditoriums
    OTHER_ASSEMBLY = "other_assembly"  # D: any other assembly building
    WORSHIP = "worship"  # D: used exclusively for worship (coverage 50 %)
    IT_PARK = "it_park"  # E: Government / Government-approved / private IT park
    PCB_WHITE_CATEGORY = (
        "pcb_white_category"  # G1: Pollution Control Board white category
    )
    OTHER_INDUSTRY = "other_industry"  # G1: not white category
    LIVESTOCK_BIRDS = "livestock_birds"  # G3: farms for birds
    LIVESTOCK_ANIMALS = "livestock_animals"  # G3: farms for animals
    HOSTEL = "hostel"  # A2: hostel (50 % of A2 parking)
    HOSTEL_REDUCED = "hostel_reduced"  # A2: hostel with an educational building, old age / retirement homes, seminaries, orphanages (25 %)


# For each group: (subtypes that must all be considered when none is given,
# subtypes that apply only when declared). A declared-only subtype is a special
# regime (e.g. an IT park) the applicant has to claim.
SUBTYPES: Dict[
    OccupancyGroup, Tuple[Tuple[OccupancySubtype, ...], Tuple[OccupancySubtype, ...]]
] = {
    OccupancyGroup.A2_SPECIAL_RESIDENTIAL: (
        (),
        (OccupancySubtype.HOSTEL, OccupancySubtype.HOSTEL_REDUCED),
    ),
    OccupancyGroup.B_EDUCATIONAL: (
        (OccupancySubtype.SCHOOL, OccupancySubtype.HIGHER_EDUCATION),
        (),
    ),
    OccupancyGroup.D_ASSEMBLY: (
        (OccupancySubtype.ASSEMBLY_HALL, OccupancySubtype.OTHER_ASSEMBLY),
        (OccupancySubtype.WORSHIP,),
    ),
    OccupancyGroup.E_OFFICE: ((), (OccupancySubtype.IT_PARK,)),
    OccupancyGroup.G1_INDUSTRIAL_NON_HAZARDOUS: (
        (OccupancySubtype.PCB_WHITE_CATEGORY, OccupancySubtype.OTHER_INDUSTRY),
        (),
    ),
    OccupancyGroup.G3_LIVESTOCK: (
        (OccupancySubtype.LIVESTOCK_BIRDS, OccupancySubtype.LIVESTOCK_ANIMALS),
        (),
    ),
}

YardName = Literal["rear", "side_1", "side_2"]

# Yard -> (narrowest-distance field, average-width field) on PlanFacts.
YARD_FIELDS: Dict[str, Tuple[str, str]] = {
    "front": ("front_setback_m", "front_setback_avg_m"),
    "rear": ("rear_setback_m", "rear_setback_avg_m"),
    "side_1": ("side_setback_1_m", "side_setback_1_avg_m"),
    "side_2": ("side_setback_2_m", "side_setback_2_avg_m"),
}


class PlanFacts(BaseModel):
    """Measurable parameters of a building plan.

    Yard distances (``*_setback_m``) are the narrowest distance between the
    building and that plot boundary; the ``*_avg_m`` fields are the average
    width (yard area / boundary length) that Table 4 also limits since 2025.
    Only the plot, the built-up area, the jurisdiction and the occupancy are
    required. Anything else left empty (``None``) means the plan does not
    state it: a check that depends on it is reported as ``needs_input``,
    never filled with an assumed value.
    """

    jurisdiction: Jurisdiction = Field(
        ...,
        description="Local authority jurisdiction (KPBR for Panchayat, KMBR for Municipality)",
    )
    panchayat_category: Optional[PanchayatCategory] = Field(
        default=None,
        description="Category I or II Village Panchayat (KPBR Table 6 limits differ); ignored for municipalities",
    )
    occupancy: OccupancyGroup = Field(
        ...,
        description="Occupancy group under Rule 25",
    )
    occupancy_subtype: Optional[OccupancySubtype] = Field(
        default=None,
        description="Distinction inside the group that changes a limit (e.g. school vs higher education)",
    )
    plot_area_sqm: float = Field(
        ...,
        gt=0,
        description="Total legal plot area in square metres (1 cent = ~40.47 m²)",
    )
    built_up_area_sqm: float = Field(
        ...,
        gt=0,
        description="Built-up area: total area covered at all floor levels (Rule 2(1)(p))",
    )
    total_floor_area_sqm: Optional[float] = Field(
        default=None,
        gt=0,
        description=(
            "Total floor area: built-up area less porches, half of open verandahs/balconies, "
            "parking, service rooms etc. (Rule 2(1)(aqa)); the basis for FSI and parking"
        ),
    )
    ground_coverage_sqm: Optional[float] = Field(
        default=None,
        gt=0,
        description="Covered area: the largest area covered by the building at any storey",
    )
    building_height_m: Optional[float] = Field(
        default=None,
        gt=0,
        description="Height of the building in metres (stair rooms excluded)",
    )
    number_of_floors: Optional[int] = Field(
        default=None,
        ge=1,
        description="Number of floors, excluding the stair room",
    )
    dwelling_units: Optional[int] = Field(
        default=None,
        ge=1,
        description="Number of dwelling units (Group A1); three or more make an apartment",
    )
    dwelling_unit_floor_areas_sqm: Optional[List[float]] = Field(
        default=None,
        description="Floor area of each dwelling unit (apartments; Table 9 parking)",
    )
    road_width_m: Optional[float] = Field(
        default=None,
        gt=0,
        description="Abutting access road width in metres (recorded; no check uses it yet)",
    )
    front_setback_m: Optional[float] = Field(
        default=None,
        ge=0,
        description="Narrowest distance from the front plot boundary to the building, in metres",
    )
    rear_setback_m: Optional[float] = Field(
        default=None,
        ge=0,
        description="Narrowest distance from the rear plot boundary to the building, in metres",
    )
    side_setback_1_m: Optional[float] = Field(
        default=None,
        ge=0,
        description="Narrowest distance from side boundary 1 to the building, in metres",
    )
    side_setback_2_m: Optional[float] = Field(
        default=None,
        ge=0,
        description="Narrowest distance from side boundary 2 to the building, in metres",
    )
    front_setback_avg_m: Optional[float] = Field(
        default=None, ge=0, description="Average width of the front yard, in metres"
    )
    rear_setback_avg_m: Optional[float] = Field(
        default=None, ge=0, description="Average width of the rear yard, in metres"
    )
    side_setback_1_avg_m: Optional[float] = Field(
        default=None, ge=0, description="Average width of side yard 1, in metres"
    )
    side_setback_2_avg_m: Optional[float] = Field(
        default=None, ge=0, description="Average width of side yard 2, in metres"
    )
    yards_without_openings: Optional[List[YardName]] = Field(
        default=None,
        description="Rear/side yards whose building wall has no door or window (Rule 26(4) provisos)",
    )
    adjoining_owner_consent: Optional[bool] = Field(
        default=None,
        description="Written consent of the adjoining owner for a side/rear yard under 50 cm (Rule 26(4))",
    )
    parking_slots_provided: Optional[int] = Field(
        default=None,
        ge=0,
        description="Number of car parking spaces provided on site",
    )
    # Metadata for PDF traceability
    source_pdf_page: Optional[int] = Field(
        default=None,
        description="Page number in original PDF drawing where parameters were located",
    )
    bounding_boxes: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Bounding box coordinates on the drawing page for redline overlays",
    )

    @model_validator(mode="after")
    def _consistent(self) -> "PlanFacts":
        if self.occupancy_subtype is not None:
            enumerated, declared = SUBTYPES.get(self.occupancy, ((), ()))
            if self.occupancy_subtype not in enumerated + declared:
                raise ValueError(
                    f"occupancy_subtype '{self.occupancy_subtype.value}' does not apply "
                    f"to Group {self.occupancy.value}"
                )
        if (
            self.total_floor_area_sqm is not None
            and self.total_floor_area_sqm > self.built_up_area_sqm + 0.01
        ):
            raise ValueError(
                "total_floor_area_sqm cannot exceed built_up_area_sqm "
                "(total floor area is the built-up area less exclusions)"
            )
        if self.dwelling_unit_floor_areas_sqm is not None:
            if any(a <= 0 for a in self.dwelling_unit_floor_areas_sqm):
                raise ValueError("dwelling unit floor areas must be positive")
            if self.dwelling_units is not None and self.dwelling_units != len(
                self.dwelling_unit_floor_areas_sqm
            ):
                raise ValueError(
                    "dwelling_unit_floor_areas_sqm must list one area per dwelling unit"
                )
        for min_field, avg_field in YARD_FIELDS.values():
            minimum = getattr(self, min_field)
            average = getattr(self, avg_field)
            if (
                minimum is not None
                and average is not None
                and average + 0.005 < minimum
            ):
                raise ValueError(
                    f"{avg_field} cannot be below the narrowest distance {min_field}"
                )
        return self


class RuleSource(BaseModel):
    """Where a rule value comes from in the official gazette."""

    document: str
    notification: str
    rule: str
    table: Optional[str] = None
    pages: List[int] = Field(default_factory=list)
    url: str


CheckStatus = Literal["pass", "fail", "needs_input", "not_applicable"]


class RuleCheck(BaseModel):
    """Outcome of one rule check, with the gazette source of its limit."""

    id: str = Field(..., description="Stable check id, e.g. 'coverage', 'rear_yard'")
    parameter: str
    status: CheckStatus
    actual_value: Optional[float] = None
    required_value: Optional[float] = None
    comparison: Literal["max", "min"] = "max"
    unit: str = ""
    rule_reference: str = ""
    detail: str = ""
    missing_facts: List[str] = Field(default_factory=list)
    notes: List[str] = Field(default_factory=list)
    sources: List[RuleSource] = Field(default_factory=list)


class RuleViolation(BaseModel):
    """A mathematically or legally verified statutory infraction."""

    rule_reference: str = Field(
        ..., description="Statutory rule citation, e.g. 'KPBR 2019 r.27(2), Table 6'"
    )
    parameter: str = Field(..., description="Building parameter in violation")
    severity: str = Field(
        ..., description="'high' (critical safety/setback), 'medium', or 'low'"
    )
    actual_value: float = Field(..., description="Actual value provided in the plan")
    required_value: float = Field(..., description="Statutory required threshold")
    unit: str = Field(..., description="Measurement unit (m, %, ratio, slots)")
    deficit: float = Field(
        ...,
        description="Amount by which plan falls short or exceeds the permissible limit",
    )
    description: str = Field(
        ..., description="Human-readable explanation for engineers"
    )
    statutory_clause: str = Field(
        ..., description="Exact clause / table description from KMBR/KPBR 2019"
    )
    concession_applied: Optional[str] = Field(
        default=None,
        description="Provision that relaxed the requirement, if any (e.g. small plots, Rule 50)",
    )
    page_number: Optional[int] = Field(
        default=None,
        description="Page number in the submitted PDF where violation occurs",
    )


class ComplianceEvaluation(BaseModel):
    """Complete deterministic compliance evaluation result.

    ``status`` is ``pass`` only when every applicable check passed, ``fail``
    when any failed, and ``incomplete`` when none failed but some need facts
    the plan does not give (``missing_facts``). ``is_compliant`` mirrors
    ``status == "pass"``.
    """

    status: Optional[Literal["pass", "fail", "incomplete"]] = None
    is_compliant: bool
    summary_verdict: str
    violations: List[RuleViolation]
    checks: List[RuleCheck] = Field(default_factory=list)
    missing_facts: List[str] = Field(default_factory=list)
    not_checked: List[str] = Field(default_factory=list)
    rules_version: str = ""
    coverage_percent: Optional[float] = None
    max_coverage_percent: Optional[float] = None
    fsi_actual: Optional[float] = None
    fsi_basis: Optional[Literal["total_floor_area", "built_up_area"]] = None
    base_fsi: Optional[float] = None
    max_fsi_permitted: Optional[float] = None
    parking_required: Optional[int] = None
    parking_slots_provided: Optional[int] = None
    concessions_eligible: List[str] = Field(default_factory=list)
    applied_concessions: List[str] = Field(default_factory=list)
    rule_citations: List[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _status(self) -> "ComplianceEvaluation":
        if self.status is None:
            self.status = "pass" if self.is_compliant else "fail"
        return self
