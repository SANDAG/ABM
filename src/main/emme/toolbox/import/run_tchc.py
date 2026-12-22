#//////////////////////////////////////////////////////////////////////////////
#////                                                                       ///
#//// Copyright RSG, 2026.                                                  ///
#//// Rights to use and modify are granted to the                           ///
#//// San Diego Association of Governments and partner agencies.            ///
#//// This copyright notice must be preserved.                              ///
#////                                                                       ///
#//// import/run_tchc.py                                                    ///
#////                                                                       ///
#////                                                                       ///
#////                                                                       ///
#////                                                                       ///
#//////////////////////////////////////////////////////////////////////////////
#
# Recomputes TCHC roadway capacity, travel time and intersection delay for the
# links of the TNED highway network and writes the results back into the input
# geodatabase. Runs after run4Ds and before import_network, so that
# import_network reads refreshed capacities.
# Writes output fields in place by HWYCOV0_ID so existing non-output schema and
# field types are preserved.
#
# The capacity calculation engine, a Python port of the FORTRAN TCHC procedure,
# is included below ahead of the geodatabase driver.
#
# Links are processed when any of the period capacity, time or delay fields is
# empty, or when the link is listed in the file given by link_id_file. GC and
# PLC are inputs as well as outputs, so they do not take part in that test.
#
# Inputs:
#    path: scenario directory, containing conf/ and input/
#    source: input network geodatabase. Default is the single *.gdb in <path>/input
#    station_file: count station hourly percentages, CSV or fixed width, one row
#        per (station ID, direction) with 24 hourly columns
#    gc_file: green-to-cycle ratio lookup table (gc.csv)
#    link_id_file: optional list of HWYCOV0_ID to recompute unconditionally
#    managed_lane_capacity_rate: capacity multiplier for HOV3+ and managed lanes
#    freeway_capacity_rate: capacity multiplier for general purpose freeways
#    recompute_all: recompute every link instead of only those missing outputs
#    treat_zero_as_missing: treat a stored zero as a missing value
#    dry_run: compute and report without writing to the geodatabase
#
# Files referenced:
#    <source>: TNED_HwyNet and TNED_HwyNodes layers
#    conf/sandag_abm.properties
#
# Script example:
"""
    import os
    modeller = inro.modeller.Modeller()
    main_directory = os.path.dirname(os.path.dirname(modeller.desktop.project.path))
    run_tchc = modeller.tool("sandag.import.run_tchc")
    run_tchc(path=main_directory, dry_run=True)
"""


TOOLBOX_ORDER = 11


import inro.modeller as _m

from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Dict, List
import csv
import glob as _glob
import pandas as pd
import geopandas as gpd
import re
import traceback as _traceback
import os
import datetime


_join = os.path.join
_dir = os.path.dirname


# ==================================================================
# Capacity calculation engine
# ==================================================================

# Fallback speed (mph) by functional class, 0-indexed: FC 1..14
DEFAULT_SPEED_BY_FUNCTIONAL_CLASS = [65, 45, 40, 35, 30, 40, 35, 65, 30, 30, 50, 25, 25, 30]

# Turn-lane capacity per lane (veh/hr) by functional class, 0-indexed: FC 1..10
TURN_CAPACITY_BY_FUNCTIONAL_CLASS = [250, 250, 150, 100, 100, 100, 100, 100, 100, 0]

# Fallback left-turn lanes
# FORTRAN mlf(fc, control) defaults used when ABLL/BALL is invalid (<1 or >9).
LEFT_TURN_DEFAULT_BY_FUNCTIONAL_CLASS_AND_CONTROL = {
    (2, 1): 2,
    (2, 2): 1,
    (2, 3): 1,
    (3, 1): 1,
    (3, 2): 1,
    (3, 3): 1,
    (4, 1): 1,
    (4, 2): 1,
    (9, 1): 1,
    (9, 2): 1,
    (9, 3): 1,
}

@dataclass
class TCHCLink:
    # identifiers
    link_identifier: int
    link_name: str
    length_feet: float
    functional_class: int              # functional class
    high_occupancy_vehicle_class: int  # 1=mix, 2=hov2, 3=hov3, 4=toll
    median_type: int                   # median type
    directionality: int                # 1=one-way, 2=two-way
    station_identifier: int
    project_identifier: int

    # nodes
    from_node_identifier: int
    to_node_identifier: int

    # speed (coded or default from mspd[fc])
    is_rural: bool = False             # rural area indicator
    speed: int = 35
    alt_speed: int = 35

    # lanes: [period][dir]
    lane_count_by_period_and_direction: List[List[int]] = field(default_factory=lambda: [[0, 0], [0, 0], [0, 0]])
    auxiliary_lane_count_by_direction: List[int] = field(default_factory=lambda: [0, 0])

    # per-link capacity per direction (aatplc)
    planned_lane_capacity_by_direction: List[int] = field(default_factory=lambda: [0, 0])

    # cross-street functional class per direction (aatxfc, default 7)
    cross_street_functional_class_by_direction: List[int] = field(default_factory=lambda: [7, 7])

    # control / turn lanes
    control_type_by_direction: List[int] = field(default_factory=lambda: [0, 0])
    through_lane_count_by_direction: List[int] = field(default_factory=lambda: [0, 0])
    right_turn_lane_count_by_direction: List[int] = field(default_factory=lambda: [0, 0])
    left_turn_lane_count_by_direction: List[int] = field(default_factory=lambda: [0, 0])
    green_cycle_value_by_direction: List[int] = field(default_factory=lambda: [0, 0])

    # outputs
    link_travel_time_minutes_by_period_and_direction: List[List[float]] = field(default_factory=lambda: [[999, 999], [999, 999], [999, 999]])
    intersection_delay_minutes_by_period_and_direction: List[List[float]] = field(default_factory=lambda: [[0, 0], [0, 0], [0, 0]])
    hourly_capacity_by_period_and_direction: List[List[float]] = field(default_factory=lambda: [[0, 0], [0, 0], [0, 0]])
    period_capacity_by_period_and_direction: List[List[float]] = field(default_factory=lambda: [[999999, 999999], [999999, 999999], [999999, 999999]])
    intersection_hourly_capacity_by_period_and_direction: List[List[float]] = field(default_factory=lambda: [[999999, 999999], [999999, 999999], [999999, 999999]])
    intersection_capacity_by_period_and_direction: List[List[float]] = field(default_factory=lambda: [[999999, 999999], [999999, 999999], [999999, 999999]])

    # resolved from the lookup tables and written back; None where nothing was resolved
    resolved_green_cycle_by_direction: List = field(default_factory=lambda: [None, None])


@dataclass
class TCHCContext:
    """
    Scenario-level parameters and lookup tables consumed by ``apply_tchc``.

    These are typically loaded once from external data sources (count station
    files, green/cycle tables, HOV-freeway mappings, border
    delay tables) and shared across all links in a single model run.
    """

    managed_lane_capacity_rate: float    # multiplier for HOV3+/managed lanes (typically 1.0)
    freeway_capacity_rate: float         # multiplier for GP freeway/FC8 capacity (typically 1.0)

    # node_id -> approach count (2-4): non-connector links touching each node
    approach_count: Dict[int, int]

    # [period][direction][station_id] -> peak-period expansion factor
    station_peak_period_factor: List[List[List[float]]]

    # GC ratio lookup tables (integer percentages):
    #   signal:     [approach_count-1][fc-1][cross_fc-1]  (4x9x9)
    #   4-way stop: [fc-1][cross_fc-1]                    (9x9)
    #   2-way stop: [cross_fc-1]                          (9,)
    signal_green_cycle_lookup: List[List[List[int]]]
    four_way_stop_green_cycle_lookup: List[List[int]]
    two_way_stop_green_cycle_lookup: List[int]

    time_period_adjustments: bool = False


def miles(ft):
    return ft / 5280.0


def _set_period_capacities(link, period_index, direction_index, peak_period_factor,
                           intersection_hourly_capacity=None):
    """Finalize FME CP/CX after hourly capacity and control overrides.

    An absent intersection constraint preserves the unconstrained CX sentinel.
    Toll booths supply a separate intersection rate; ordinary controls use CH.
    """
    hourly_capacity = link.hourly_capacity_by_period_and_direction[period_index][direction_index]
    link.period_capacity_by_period_and_direction[period_index][direction_index] = round(
        hourly_capacity * peak_period_factor, 3)
    link.intersection_capacity_by_period_and_direction[period_index][direction_index] = (
        999999 if intersection_hourly_capacity is None
        else round(intersection_hourly_capacity * peak_period_factor, 3)
    )
    if intersection_hourly_capacity is not None:
        link.hourly_capacity_by_period_and_direction[period_index][direction_index] = intersection_hourly_capacity


def apply_tchc(link, ctx):
    """Compute capacity, travel time, and generalized cost for one link.

    Mutates ``link`` in place, populating all output fields. 

    Args:
        link: Link to process.  Output fields are overwritten.
        ctx: Shared scenario parameters and lookup tables.

    """


    distance_miles = miles(link.length_feet)

    # link speed (use coded speed, or FC default)
    speed_miles_per_hour = link.speed
    if link.alt_speed > 0 and link.alt_speed < 75:
        speed_miles_per_hour = link.alt_speed
        
    travel_time_minutes = distance_miles * 60.0 / float(speed_miles_per_hour)

    # ---- station resolution ----
    # HOV lanes share count stations with the adjacent GP freeway.
    # Chain: HOV link_id -> freeway link_id -> station_id.
    # Non-freeway links and unresolved stations default to station 1.
    station_id = link.station_identifier
    if link.high_occupancy_vehicle_class in (2, 3):
        station_id = 0

    if station_id < 1 or (link.functional_class != 1):
        station_id = 1

    # ---- direction loop: AB (dir 0) then BA (dir 1) if two-way ----
    for direction_index in range(2):
        if link.directionality == 1 and direction_index == 1:
            continue

        # encode default planned lane capacity (AB/BA PLC)
        plc = link.planned_lane_capacity_by_direction[direction_index]
        if plc is None or plc <= 0:
            if link.functional_class == 1:
                link.planned_lane_capacity_by_direction[direction_index] = 2000.0
            elif link.functional_class in [2,3,4,5,7,8]:
                link.planned_lane_capacity_by_direction[direction_index] = 1800.0
            elif link.functional_class == 6:
                link.planned_lane_capacity_by_direction[direction_index] = 950.0
            elif link.functional_class == 9:
                link.planned_lane_capacity_by_direction[direction_index] = 1200.0
            
            # rural override
            if link.is_rural and link.functional_class != 1:
                if any(link.lane_count_by_period_and_direction[period_index][direction_index] >= 2 for period_index in range(3)):
                    link.planned_lane_capacity_by_direction[direction_index] = 1150.0
                else:
                    link.planned_lane_capacity_by_direction[direction_index] = 950.0
                
        # TNED codes AB* intersection fields at the TO (B) end, so the approach
        # node is the link's downstream end for that direction.
        node_id = link.to_node_identifier if direction_index == 0 else link.from_node_identifier
        approach_count = ctx.approach_count.get(node_id, 3)

        for period_index in range(3):
            lane_count = link.lane_count_by_period_and_direction[period_index][direction_index]
            if lane_count == 9:
                # Closure takes precedence over control floors and capacity sentinels.
                link.hourly_capacity_by_period_and_direction[period_index][direction_index] = 0.0
                link.period_capacity_by_period_and_direction[period_index][direction_index] = 0.0
                link.intersection_capacity_by_period_and_direction[period_index][direction_index] = 0.0
                continue

            link.link_travel_time_minutes_by_period_and_direction[period_index][direction_index] = travel_time_minutes

            # fc==10 (zone connector): only gets travel time, no capacity
            if link.functional_class == 10:
                continue

            # ---- peak-period factor ----
            # Converts hourly capacity to period capacity. For freeways,
            # direction is inferred from the link name (NB/WB = reverse)
            # rather than the loop index.
            if link.functional_class == 1:
                peak_factor_direction_index = 1 if ("NB" in link.link_name or "WB" in link.link_name) else 0
            else:
                peak_factor_direction_index = direction_index

            peak_period_factor = ctx.station_peak_period_factor[period_index][peak_factor_direction_index][station_id]

            # PPF validation (FORTRAN: must be in [1.0, 15.0], else fallback to station 1)
            if peak_period_factor < 1.0 or peak_period_factor > 15.0:
                peak_period_factor = ctx.station_peak_period_factor[period_index][peak_factor_direction_index][1]

            # ---- base mid-block capacity by facility type ----
            if link.functional_class == 1:
                # freeway capacity from per-link field, bounded [1900, 2100];
                # the AB value is used for both directions
                freeway_capacity_per_lane = link.planned_lane_capacity_by_direction[direction_index]

                freeway_capacity_per_lane = min(freeway_capacity_per_lane, 2100.0)
                freeway_capacity_per_lane = max(freeway_capacity_per_lane, 1900.0)
                link.planned_lane_capacity_by_direction[direction_index] = freeway_capacity_per_lane

                directional_capacity = lane_count * freeway_capacity_per_lane + link.auxiliary_lane_count_by_direction[direction_index] * 1200.0
                if link.high_occupancy_vehicle_class == 1:
                    directional_capacity *= ctx.freeway_capacity_rate
                if link.high_occupancy_vehicle_class in (2, 3):
                    directional_capacity = lane_count * 2000.0
                if link.high_occupancy_vehicle_class == 3:
                    directional_capacity *= ctx.managed_lane_capacity_rate
                if link.project_identifier in (613, 614):
                    directional_capacity *= ctx.managed_lane_capacity_rate

            elif link.functional_class == 8:
                # fwy-fwy connector: check for ACCESS special case
                if "ACCESS" in link.link_name:
                    link.hourly_capacity_by_period_and_direction[period_index][direction_index] = 9999.0
                    link.period_capacity_by_period_and_direction[period_index][direction_index] = 999999.0
                    link.intersection_capacity_by_period_and_direction[period_index][direction_index] = 999999.0
                    continue
                directional_capacity = lane_count * 1800.0
                if link.high_occupancy_vehicle_class > 1:
                    directional_capacity *= ctx.managed_lane_capacity_rate
                elif link.high_occupancy_vehicle_class == 1:
                    directional_capacity *= ctx.freeway_capacity_rate

            elif link.functional_class == 9:
                directional_capacity = lane_count * 1200.0

            else:
                # arterials (fc 2-7)
                # check for rural links
                if link.planned_lane_capacity_by_direction[direction_index] == 950 and lane_count < 2 and link.is_rural:
                    directional_capacity = 950.0
                else:
                    # to accommodate existing (plc 950) and new (plc 1150) rural links with 2+ lanes
                    if link.planned_lane_capacity_by_direction[direction_index] in (950,1150) and lane_count >= 2 and link.is_rural:
                        directional_capacity = lane_count * 1150 - 300.0
                    else:
                        directional_capacity = lane_count * 1800.0 - 300.0
                    if link.median_type < 2:
                        directional_capacity -= 200.0

            link.hourly_capacity_by_period_and_direction[period_index][direction_index] = directional_capacity

            # ---- turn-lane sanitization ----
            # Values >7 are invalid (zeroed); 7 is a special code meaning
            # "1 lane present but not explicitly counted".
            through_lane_count = link.through_lane_count_by_direction[direction_index]
            right_turn_lane_count = link.right_turn_lane_count_by_direction[direction_index]
            left_turn_lane_count = link.left_turn_lane_count_by_direction[direction_index]
            control_type = link.control_type_by_direction[direction_index]

            # FORTRAN parity: when ABLL/BALL is invalid (<1 or >9), fall back to
            # mlf(functional_class, control_type) where that table is defined.
            if left_turn_lane_count < 1 or left_turn_lane_count > 9:
                fallback_left_turn_lane_count = LEFT_TURN_DEFAULT_BY_FUNCTIONAL_CLASS_AND_CONTROL.get(
                    (link.functional_class, control_type)
                )
                if fallback_left_turn_lane_count is not None:
                    left_turn_lane_count = fallback_left_turn_lane_count

            if through_lane_count > 7:
                through_lane_count = 0
            if right_turn_lane_count > 7:
                right_turn_lane_count = 0
            if left_turn_lane_count > 7:
                left_turn_lane_count = 0
            if through_lane_count == 7:
                through_lane_count = 1
            if right_turn_lane_count == 7:
                right_turn_lane_count = 1
            if left_turn_lane_count == 7:
                left_turn_lane_count = 1

            # fallback: if no through lanes, promote highest turn lane
            if through_lane_count < 1:
                approach_count = 3
                if right_turn_lane_count > left_turn_lane_count:
                    through_lane_count = right_turn_lane_count
                    right_turn_lane_count = 0
                else:
                    through_lane_count = left_turn_lane_count
                    left_turn_lane_count = 0

            # ---- intersection capacity by control type ----
            cross_street_functional_class = link.cross_street_functional_class_by_direction[direction_index]
            # clamp cross_fc to valid index (1-based in FORTRAN, 0-based here)
            cross_street_functional_class_index = max(0, min(cross_street_functional_class - 1, 8))
            intersection_hourly_capacity = None

            if control_type == 1:  # signal (FORTRAN 610)
                link.intersection_delay_minutes_by_period_and_direction[period_index][direction_index] = 0.17
                # gc override: use lookup only if coded gc < 10
                green_cycle_value = link.green_cycle_value_by_direction[direction_index]
                if green_cycle_value < 10:
                    green_cycle_value = ctx.signal_green_cycle_lookup[min(approach_count, 4) - 1][link.functional_class - 1][cross_street_functional_class_index]
                link.resolved_green_cycle_by_direction[direction_index] = green_cycle_value
                green_cycle_factor = green_cycle_value / 100.0
                turn_capacity_per_lane = (
                    TURN_CAPACITY_BY_FUNCTIONAL_CLASS[link.functional_class - 1]
                    if link.functional_class <= len(TURN_CAPACITY_BY_FUNCTIONAL_CLASS)
                    else 100
                )
                directional_capacity = (
                    through_lane_count * 1800.0 * green_cycle_factor
                    + (right_turn_lane_count + left_turn_lane_count) * turn_capacity_per_lane
                )
                if directional_capacity < 1000.0:
                    directional_capacity = 1000.0
                link.intersection_hourly_capacity_by_period_and_direction[period_index][direction_index] = directional_capacity
                intersection_hourly_capacity = directional_capacity

            elif control_type == 2:  # 4-way stop (FORTRAN 620)
                link.intersection_delay_minutes_by_period_and_direction[period_index][direction_index] = 0.20
                green_cycle_value = link.green_cycle_value_by_direction[direction_index]
                if green_cycle_value < 1:
                    green_cycle_value = ctx.four_way_stop_green_cycle_lookup[link.functional_class - 1][cross_street_functional_class_index]
                link.resolved_green_cycle_by_direction[direction_index] = green_cycle_value
                green_cycle_factor = green_cycle_value / 100.0
                turn_capacity_per_lane = (
                    TURN_CAPACITY_BY_FUNCTIONAL_CLASS[link.functional_class - 1]
                    if link.functional_class <= len(TURN_CAPACITY_BY_FUNCTIONAL_CLASS)
                    else 100
                )
                directional_capacity = (
                    through_lane_count * 1800.0 * green_cycle_factor
                    + (right_turn_lane_count + left_turn_lane_count) * turn_capacity_per_lane
                )
                if directional_capacity < 500.0:
                    directional_capacity = 500.0
                link.intersection_hourly_capacity_by_period_and_direction[period_index][direction_index] = directional_capacity
                intersection_hourly_capacity = directional_capacity

            elif control_type == 3:  # 2-way stop (FORTRAN 630)
                link.intersection_delay_minutes_by_period_and_direction[period_index][direction_index] = 0.20
                green_cycle_value = ctx.two_way_stop_green_cycle_lookup[cross_street_functional_class_index]
                link.resolved_green_cycle_by_direction[direction_index] = green_cycle_value
                green_cycle_through_factor = green_cycle_value / 100.0
                green_cycle_right_factor = green_cycle_value / 100.0
                green_cycle_left_factor = green_cycle_value / 100.0
                # FORTRAN checks the free-right code before sanitization, so re-read the raw value
                if link.right_turn_lane_count_by_direction[direction_index] == 7:
                    green_cycle_right_factor = 1.0
                    right_turn_lane_count = 1
                directional_capacity = (
                    through_lane_count * 500.0 * green_cycle_through_factor
                    + right_turn_lane_count * 500.0 * green_cycle_right_factor
                    + left_turn_lane_count * 500.0 * green_cycle_left_factor
                )
                if directional_capacity < 500.0:
                    directional_capacity = 500.0
                link.intersection_hourly_capacity_by_period_and_direction[period_index][direction_index] = directional_capacity
                intersection_hourly_capacity = directional_capacity

            elif control_type == 4 and period_index != 1:  # ramp meter off-peak (FORTRAN 640)
                link.intersection_delay_minutes_by_period_and_direction[period_index][direction_index] = 0.50
                directional_capacity = 1000.0
                if link.green_cycle_value_by_direction[direction_index] >= 1:
                    green_cycle_through_factor = link.green_cycle_value_by_direction[direction_index] / 100.0
                    directional_capacity *= green_cycle_through_factor
                link.intersection_hourly_capacity_by_period_and_direction[period_index][direction_index] = directional_capacity
                intersection_hourly_capacity = directional_capacity

            elif control_type == 5 and period_index != 1:  # ramp meter off-peak (FORTRAN 650)
                link.intersection_delay_minutes_by_period_and_direction[period_index][direction_index] = 0.50
                directional_capacity = 1000.0
                if link.green_cycle_value_by_direction[direction_index] >= 1:
                    green_cycle_through_factor = link.green_cycle_value_by_direction[direction_index] / 100.0
                    directional_capacity *= green_cycle_through_factor
                link.intersection_hourly_capacity_by_period_and_direction[period_index][direction_index] = directional_capacity
                intersection_hourly_capacity = directional_capacity

            elif control_type == 6:  # rail crossing (FORTRAN 660)
                link.intersection_delay_minutes_by_period_and_direction[period_index][direction_index] = 0.02
                intersection_hourly_capacity = directional_capacity

            elif control_type == 7:  # toll / border (FORTRAN 670)
                # FME distinguishes roadway HCAP from booth XCAP. Keep HCAP
                # hourly here so finalization applies the period factor once.

                # assert a minimum PLC value for this calc
                min_plc = 950 if link.is_rural else 1200 if link.functional_class in [8,9] else 1800
                directional_capacity = (
                    lane_count * max(min_plc, link.planned_lane_capacity_by_direction[direction_index])
                    + link.auxiliary_lane_count_by_direction[direction_index] * 1200.0
                )
                
                link.intersection_hourly_capacity_by_period_and_direction[period_index][direction_index] = directional_capacity
                link.intersection_delay_minutes_by_period_and_direction[period_index][direction_index] = 1.0
                intersection_hourly_capacity = directional_capacity

            # FME final outputs use the final HCAP, not the pre-control base.
            # Controls 1-6 already set in their respective branches; toll booths (control_type 7) have their own rate.
            if control_type == 7:
                intersection_hourly_capacity = lane_count * 500.0
            _set_period_capacities(
                link, period_index, direction_index, peak_period_factor,
                intersection_hourly_capacity)



# ---------------------------------------------------------------------------
# Green/cycle ratio lookup tables (gc.csv)
# ---------------------------------------------------------------------------

GREEN_CYCLE_CLASS_COUNT = 9  # functional classes 1-9 in both table dimensions


@dataclass
class GreenCycleLookups:
    """The three green/cycle tables consumed by ``TCHCContext``.

    Values are integer percentages (G/C x 100), matching what ``apply_tchc``
    divides by 100 and compares against its coded-value thresholds.
    """

    signal: List[List[List[int]]]   # [approach_count-1][fc-1][cross_fc-1]
    four_way_stop: List[List[int]]  # [fc-1][cross_fc-1]
    two_way_stop: List[int]         # [cross_fc-1]


def _normalize_control_label(label):
    return re.sub(r"[^a-z0-9]", "", label.strip().lower())


def _empty_class_table():
    return [[0] * GREEN_CYCLE_CLASS_COUNT for _ in range(GREEN_CYCLE_CLASS_COUNT)]


def load_green_cycle_lookups(path, two_way_stop_roadway_class=7):
    """Read green/cycle ratios from a gc.csv-style file.

    Expected layout: column 1 is the intersection control type
    (``Signal - 4 Leg``, ``Signal - 3 Leg``, ``Signal - 2 Leg``,
    ``4-Way Stop``, and optionally ``2-Way Stop``), column 2 is the roadway
    functional class, and the remaining columns are the crossroad functional
    classes named in the header.

    Ratios coded as fractions (0.35) are rescaled to percentages (35); files
    already in percent are left alone.
    """
    with open(path, newline="") as handle:
        rows = list(csv.reader(handle))
    if len(rows) < 2:
        raise Exception("%s: no data rows" % path)

    header = rows[0]
    cross_classes = []
    for column in header[2:]:
        column = column.strip()
        cross_classes.append(int(column) if column else 0)

    # {normalized control label: {road_fc: {cross_fc: ratio}}}
    blocks = {}
    largest_ratio = 0.0
    for line_number, row in enumerate(rows[1:], start=2):
        if not row or not row[0].strip():
            continue
        label = _normalize_control_label(row[0])
        try:
            road_class = int(row[1])
        except (IndexError, ValueError):
            raise Exception("%s line %s: bad roadway class %s" % (path, line_number, row[1:2]))
        block = blocks.setdefault(label, {})
        entries = block.setdefault(road_class, {})
        for cross_class, cell in zip(cross_classes, row[2:]):
            cell = cell.strip()
            if not cell or cross_class < 1:
                continue
            ratio = float(cell)
            entries[cross_class] = ratio
            largest_ratio = max(largest_ratio, ratio)

    # gc.csv codes ratios as fractions; apply_tchc works in percent.
    scale = 100.0 if largest_ratio <= 1.5 else 1.0

    def to_table(block):
        table = _empty_class_table()
        for road_class, entries in block.items():
            if not 1 <= road_class <= GREEN_CYCLE_CLASS_COUNT:
                continue
            for cross_class, ratio in entries.items():
                if 1 <= cross_class <= GREEN_CYCLE_CLASS_COUNT:
                    table[road_class - 1][cross_class - 1] = int(round(ratio * scale))
        return table

    signal = [_empty_class_table() for _ in range(4)]
    populated = []
    for label, block in blocks.items():
        if not label.startswith("signal"):
            continue
        legs = re.search(r"(\d)", label[len("signal"):])
        if not legs:
            raise Exception("%s: cannot read a leg count from signal block '%s'" % (path, label))
        index = int(legs.group(1)) - 1
        if not 0 <= index < 4:
            raise Exception("%s: signal leg count %s out of range 1-4" % (path, legs.group(1)))
        signal[index] = to_table(block)
        populated.append(index)
    if not populated:
        raise Exception("%s: no 'Signal - N Leg' blocks found" % path)
    # apply_tchc indexes signal[min(approach_count, 4) - 1]; fill leg counts
    # the file does not supply (typically 1 leg) from the nearest one it does.
    for index in range(4):
        if index not in populated:
            nearest = min(populated, key=lambda other: abs(other - index))
            signal[index] = [row[:] for row in signal[nearest]]

    four_way_block = blocks.get("4waystop") or blocks.get("fourwaystop")
    if four_way_block is None:
        raise Exception("%s: no '4-Way Stop' block found" % path)
    four_way_stop = to_table(four_way_block)

    two_way_block = blocks.get("2waystop") or blocks.get("twowaystop")
    if two_way_block is not None:
        two_way_source = to_table(two_way_block)
        two_way_stop = two_way_source[max(1, min(two_way_stop_roadway_class, GREEN_CYCLE_CLASS_COUNT)) - 1]
    else:
        # No 2-way stop block: use hard-coded values from FORTRAN line 108
        two_way_stop = [50,50,75,100,125,125,150,150,100]
    

    return GreenCycleLookups(
        signal=signal,
        four_way_stop=four_way_stop,
        two_way_stop=list(two_way_stop),
    )


# ==================================================================
# Geodatabase driver
# ==================================================================

LINK_LAYER = "TNED_HwyNet"
NODE_LAYER = "TNED_HwyNodes"
RURAL_LAYER = "RuralZone"


# DataTableProc appends geo_coordinates alongside the raw geometry column
GEOMETRY_COLUMNS = ("geometry", "geo_coordinates")

FEET_PER_MILE = 5280.0

# TCHC computes three periods; TNED stores five
TCHC_PERIOD_TARGETS = (("A",), ("EA", "MD", "EV"), ("P",))

# Optional legacy scaling in addition to the station period factors.
CAPACITY_FACTOR_BY_PERIOD_SUFFIX = (
    ("EA", 1.0 / 4.0),
    ("MD", 6.5 / 12.0),
    ("EV", 2.0 / 3.0),
    ("A", 1.0),
    ("P", 3.5 / 3.0),
)
CAPACITY_SENTINEL = 999999

# TCHCLink output attribute -> TNED field stem, by period and direction
OUTPUT_STEMS = (
    ("period_capacity_by_period_and_direction", "CP"),
    ("intersection_capacity_by_period_and_direction", "CX"),
    ("hourly_capacity_by_period_and_direction", "CH"),
    ("link_travel_time_minutes_by_period_and_direction", "TM"),
    ("intersection_delay_minutes_by_period_and_direction", "TX"),
)

# TCHCLink output attribute -> TNED field stem, by direction only
DIRECTIONAL_OUTPUT_STEMS = (
    ("resolved_green_cycle_by_direction", "GC"),
    ("planned_lane_capacity_by_direction", "PLC"),
)

DIRECTION_PREFIXES = ("AB", "BA")

DEFAULT_AM_HOURS = (6, 7, 8)
DEFAULT_MD_HOURS = (10, 11, 12)
DEFAULT_PM_HOURS = (15, 16, 17)

HOURS_PER_DAY = 24
STATION_KEY_COLUMNS = 2
STATION_FIXED_WIDTH = 5

# must match the bounds and fallback that apply_tchc applies to the factor it reads
FALLBACK_STATION = 1
MIN_PEAK_PERIOD_FACTOR = 1.0
MAX_PEAK_PERIOD_FACTOR = 15.0

REQUIRED_TABLE_COLUMNS = (
    "HWYCOV0_ID", "NM", "AN", "BN", "FC", "HOV", "MED", "WAY", "COSTAT", "PROJ", "SPD",
    "ABLNA", "BALNA", "ABLNMD", "BALNMD", "ABLNP", "BALNP",
    "ABAU", "BAAU", "ABPLC", "BAPLC",
    "ABCNT", "BACNT", "ABTL", "BATL", "ABRL", "BARL", "ABLL", "BALL", "ABGC", "BAGC",
)

REQUIRED_AB_COLUMNS = (
    {
        "HWYCOV0_ID", "FC", "HOV", "SPD", "MED", 
        "ABCNT",  "ABTL", "ABRL", "ABLL",
    }
    | {f"ABLN{tod}" for tod in ("A", "MD", "P")} 

)
REQUIRED_BA_COLUMNS = {"BACNT",  "BATL", "BARL", "BALL"} | {f"BALN{tod}" for tod in ("A", "MD", "P")}

# TNED codes WAY 0 the same as 2; import_network makes both two-way
TWO_WAY_CODES = (0, 2)


def output_fields():
    """[(attribute, period index, direction index, TNED field name)] for all 50 outputs."""
    fields = []
    for attribute, stem in OUTPUT_STEMS:
        for period_index, suffixes in enumerate(TCHC_PERIOD_TARGETS):
            for direction_index, prefix in enumerate(DIRECTION_PREFIXES):
                for suffix in suffixes:
                    fields.append((attribute, period_index, direction_index, prefix + stem + suffix))
    return fields


def directional_output_fields():
    """[(attribute, direction index, TNED field name)] for the per-direction outputs."""
    fields = []
    for attribute, stem in DIRECTIONAL_OUTPUT_STEMS:
        for direction_index, prefix in enumerate(DIRECTION_PREFIXES):
            fields.append((attribute, direction_index, prefix + stem))
    return fields


OUTPUT_FIELDS = output_fields()
DIRECTIONAL_OUTPUT_FIELDS = directional_output_fields()
# GC and PLC are inputs as well as outputs, so selection tests the period fields only
OUTPUT_FIELDS_BY_DIRECTION = tuple(
    [name for _a, _p, direction, name in OUTPUT_FIELDS if direction == index]
    for index in range(len(DIRECTION_PREFIXES))
)
WRITABLE_OUTPUT_FIELDS = list(dict.fromkeys(
    [name for _a, _p, _d, name in OUTPUT_FIELDS]
    + [name for _a, _d, name in DIRECTIONAL_OUTPUT_FIELDS]
))


# ------------------------------------------------------------------
# Input files
# ------------------------------------------------------------------

def adjusted_capacity(value, field_name, enabled=False):
    """Optionally scale CP/CX for its TNED period, preserving sentinels."""
    if not enabled or value is None or pd.isna(value) or value == CAPACITY_SENTINEL:
        return value
    for suffix, factor in CAPACITY_FACTOR_BY_PERIOD_SUFFIX:
        if field_name.endswith(suffix):
            return round(value * factor, 3)
    raise Exception("Cannot determine the time period for capacity field %s" % field_name)


def resolve_path(base, value):
    if not value:
        return ""
    return value if os.path.isabs(value) else _join(base, value)


def read_station_table(path):
    """Station hourly percentages: station ID, direction, then 24 hourly columns."""
    if os.path.splitext(path)[1].lower() in (".csv", ".txt"):
        table = pd.read_csv(path)
    else:
        table = pd.read_fwf(path, widths=[STATION_FIXED_WIDTH] * (STATION_KEY_COLUMNS + HOURS_PER_DAY))
    expected = STATION_KEY_COLUMNS + HOURS_PER_DAY
    if len(table.columns) < expected:
        raise Exception(
            "%s: expected at least %s columns (station, direction, 24 hours), found %s"
            % (path, expected, len(table.columns)))
    return table


def load_station_peak_period_factors(path, station_count, am_hours, md_hours, pm_hours):
    """[period][direction][station] -> factor converting hourly to period capacity."""
    table = read_station_table(path)
    columns = list(table.columns)
    stations = pd.to_numeric(table[columns[0]], errors="coerce")
    directions = pd.to_numeric(table[columns[1]], errors="coerce")
    hourly = table[columns[STATION_KEY_COLUMNS:STATION_KEY_COLUMNS + HOURS_PER_DAY]].apply(
        pd.to_numeric, errors="coerce")

    period_hours = (
        list(am_hours),
        list(md_hours),
        list(pm_hours),
    )

    size = max(station_count, int(stations.max()) + 1)
    factors = [[[0.0] * size, [0.0] * size] for _ in range(len(period_hours))]
    for period_index, hours in enumerate(period_hours):
        shares = hourly.iloc[:, hours].max(axis=1) / 100.0
        for station, direction, share in zip(stations, directions, shares):
            if pd.isna(station) or pd.isna(direction) or pd.isna(share) or share <= 0:
                continue
            direction_index = int(direction) - 1
            station_id = int(station)
            if direction_index not in (0, 1) or not 0 <= station_id < size:
                continue
            factors[period_index][direction_index][station_id] = 1.0 / share

    for period_index in range(len(period_hours)):
        for direction_index in range(2):
            fallback = factors[period_index][direction_index][FALLBACK_STATION]
            if not MIN_PEAK_PERIOD_FACTOR <= fallback <= MAX_PEAK_PERIOD_FACTOR:
                raise Exception(
                    "%s: station %s period %s direction %s factor %s is outside [%s, %s]; "
                    "every unmatched link falls back to it"
                    % (path, FALLBACK_STATION, period_index, direction_index + 1, fallback,
                       MIN_PEAK_PERIOD_FACTOR, MAX_PEAK_PERIOD_FACTOR))
    return factors


def load_lookup(path, cast=int):
    """Two column CSV -> dict, using the first two columns whatever they are named."""
    if not path:
        return {}
    table = pd.read_csv(path)
    if len(table.columns) < 2:
        raise Exception("%s: expected at least two columns" % path)
    keys = pd.to_numeric(table.iloc[:, 0], errors="coerce")
    values = pd.to_numeric(table.iloc[:, 1], errors="coerce")
    lookup = {}
    for key, value in zip(keys, values):
        if not pd.isna(key) and not pd.isna(value):
            lookup[int(key)] = cast(value)
    return lookup


def load_link_ids(path):
    if not path:
        return set()
    table = pd.read_csv(path, header=None)
    values = pd.to_numeric(table.iloc[:, 0], errors="coerce").dropna()
    return set(int(value) for value in values)


# ------------------------------------------------------------------
# Geodatabase access
# ------------------------------------------------------------------

def read_layer(source, layer_name):
    """Read a geodatabase layer from its source."""
    return gpd.read_file(source, layer=layer_name)


def read_links(source):
    links = read_layer(source, LINK_LAYER)
    missing = [name for name in REQUIRED_TABLE_COLUMNS if name not in links.columns]
    if missing:
        raise Exception("%s in %s is missing required fields: %s" % (LINK_LAYER, source, ", ".join(missing)))
    missing = [name for _a, _p, _d, name in OUTPUT_FIELDS if name not in links.columns]
    if missing:
        raise Exception("%s in %s is missing TCHC output fields: %s" % (LINK_LAYER, source, ", ".join(missing)))
    # import_network applies the same cast; the TNED export types BN as string
    for column in ("AN", "BN", "FC", "WAY", "HWYCOV0_ID"):
        links[column] = pd.to_numeric(links[column], errors="coerce").fillna(0).astype("int64")
    return links


def _python_scalar(value):
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except TypeError:
        pass
    return value.item() if hasattr(value, "item") else value


def _build_output_updates(computed_links, selected):
    required = ["HWYCOV0_ID"] + WRITABLE_OUTPUT_FIELDS
    missing = [name for name in required if name not in computed_links.columns]
    if missing:
        raise Exception("Computed results are missing writable output fields: %s" % ", ".join(missing))
    updates = computed_links.loc[selected, required].copy()
    if updates.empty:
        return {}
    updates["HWYCOV0_ID"] = pd.to_numeric(updates["HWYCOV0_ID"], errors="coerce")
    if updates["HWYCOV0_ID"].isna().any():
        bad_ids = updates.loc[updates["HWYCOV0_ID"].isna(), "HWYCOV0_ID"].tolist()[:10]
        raise Exception("Computed results contain non-numeric HWYCOV0_ID values: %s" % bad_ids)
    if updates["HWYCOV0_ID"].duplicated().any():
        duplicates = sorted(set(int(value) for value in updates.loc[updates["HWYCOV0_ID"].duplicated(), "HWYCOV0_ID"]))
        preview = ", ".join(map(str, duplicates[:10]))
        suffix = "..." if len(duplicates) > 10 else ""
        raise Exception("Computed results contain duplicate HWYCOV0_ID values: %s%s" % (preview, suffix))
    updates["HWYCOV0_ID"] = updates["HWYCOV0_ID"].astype("int64")

    by_link_id = {}
    for row in updates.itertuples(index=False):
        link_id = int(row[0])
        values = {}
        for field_index, field_name in enumerate(WRITABLE_OUTPUT_FIELDS, start=1):
            values[field_name] = _python_scalar(row[field_index])
        by_link_id[link_id] = values
    return by_link_id


def _write_links_with_ogr(source, updates, ogr):
    dataset = ogr.Open(source, 1)
    if dataset is None:
        raise Exception("Unable to open %s for in-place updates" % source)
    try:
        layer = dataset.GetLayerByName(LINK_LAYER)
        if layer is None:
            raise Exception("%s is missing layer %s" % (source, LINK_LAYER))
        layer_definition = layer.GetLayerDefn()
        fields = ["HWYCOV0_ID"] + WRITABLE_OUTPUT_FIELDS
        field_indexes = {}
        missing = []
        for field_name in fields:
            field_index = layer_definition.GetFieldIndex(field_name)
            if field_index < 0:
                missing.append(field_name)
            else:
                field_indexes[field_name] = field_index
        if missing:
            raise Exception("%s in %s is missing writable output fields: %s" % (LINK_LAYER, source, ", ".join(missing)))

        updated = set()
        layer.ResetReading()
        feature = layer.GetNextFeature()
        while feature is not None:
            link_id = _python_scalar(feature.GetField(field_indexes["HWYCOV0_ID"]))
            try:
                link_id = int(link_id) if link_id is not None else None
            except (TypeError, ValueError):
                link_id = None
            values = updates.get(link_id)
            if values is not None:
                for field_name in WRITABLE_OUTPUT_FIELDS:
                    value = values[field_name]
                    field_index = field_indexes[field_name]
                    if value is None:
                        feature.UnsetField(field_index)
                    else:
                        feature.SetField(field_index, value)
                if layer.SetFeature(feature) != 0:
                    raise Exception("Failed to update %s=%s in %s" % ("HWYCOV0_ID", link_id, LINK_LAYER))
                updated.add(link_id)
            feature = layer.GetNextFeature()

        missing_ids = sorted(set(updates.keys()) - updated)
        if missing_ids:
            preview = ", ".join(map(str, missing_ids[:10]))
            suffix = "..." if len(missing_ids) > 10 else ""
            raise Exception(
                "%s in %s is missing %s selected HWYCOV0_ID value(s): %s%s"
                % (LINK_LAYER, source, len(missing_ids), preview, suffix)
            )
        return len(updated)
    finally:
        dataset = None


def write_links(source, computed_links, selected):
    updates = _build_output_updates(computed_links, selected)
    if not updates:
        return 0, "none"
    try:
        from osgeo import ogr
    except ImportError:
        raise Exception("In-place updates require osgeo.ogr, but it is not available")
    return _write_links_with_ogr(source, updates, ogr), "osgeo.ogr"


def length_feet(links):
    if "SHAPE_Length" in links.columns:
        return pd.to_numeric(links["SHAPE_Length"], errors="coerce").fillna(0.0)
    if "LENGTH" in links.columns:
        return pd.to_numeric(links["LENGTH"], errors="coerce").fillna(0.0) * FEET_PER_MILE
    raise Exception("%s has neither SHAPE_Length nor LENGTH" % LINK_LAYER)




# ------------------------------------------------------------------
# Network topology
# ------------------------------------------------------------------

def two_way_mask(links):
    return links["WAY"].isin(TWO_WAY_CODES)


def build_approach_counts(links):
    """Approaches per node; a link approaches the node at its downstream end."""
    roads = links[(links["FC"] >= 1) & (links["FC"] <= 9)]
    approaches = pd.concat([roads["BN"], roads.loc[two_way_mask(roads), "AN"]])
    counts = approaches.value_counts().clip(2, 4)
    return dict((int(node), int(count)) for node, count in counts.items())


def normalize_nm(value):
    if value is None or pd.isna(value):
        return ""
    return " ".join(str(value).upper().split())


def build_cross_street_classes(links):
    """Per node, ranked cross-street candidates used to exclude self/same-name links.

    Highest class is the lowest functional class number in 2-7.
    """
    eligible = links[(links["FC"] >= 2) & (links["FC"] <= 7)].copy()
    eligible["nm_norm"] = eligible["NM"].map(normalize_nm)
    incidence = pd.concat([
        pd.DataFrame({
            "node": eligible["AN"],
            "link": eligible["HWYCOV0_ID"],
            "fc": eligible["FC"],
            "nm_norm": eligible["nm_norm"],
        }),
        pd.DataFrame({
            "node": eligible["BN"],
            "link": eligible["HWYCOV0_ID"],
            "fc": eligible["FC"],
            "nm_norm": eligible["nm_norm"],
        }),
    ], ignore_index=True).drop_duplicates(["node", "link"])

    candidates_by_node = {}
    for node, group in incidence.groupby("node"):
        ordered = group.sort_values(["fc", "link"])[["link", "fc", "nm_norm"]]
        candidates_by_node[int(node)] = [
            (int(row.link), int(row.fc), str(row.nm_norm))
            for row in ordered.itertuples(index=False)
        ]
    return {"candidates_by_node": candidates_by_node}


def cross_street_class(tables, node_id, link_id, link_name, default=7):
    current_name = normalize_nm(link_name)
    for candidate_link, candidate_fc, candidate_name in tables["candidates_by_node"].get(int(node_id), []):
        if candidate_link == int(link_id):
            continue
        if candidate_name == current_name:
            continue
        return candidate_fc
    return default


# ------------------------------------------------------------------
# Link projection
# ------------------------------------------------------------------

def build_context(links, station_peak_period_factor,
                  green_cycle, managed_lane_capacity_rate, freeway_capacity_rate,
                  time_period_adjustments=False):
    # FIXME this method can be removed as all intermediate functionality has been deprecated
    return TCHCContext(
        managed_lane_capacity_rate=managed_lane_capacity_rate,
        freeway_capacity_rate=freeway_capacity_rate,
        approach_count=build_approach_counts(links),
        station_peak_period_factor=station_peak_period_factor,
        signal_green_cycle_lookup=green_cycle.signal,
        four_way_stop_green_cycle_lookup=green_cycle.four_way_stop,
        two_way_stop_green_cycle_lookup=green_cycle.two_way_stop,
        time_period_adjustments=time_period_adjustments,
    )


def integer(value, default=0):
    if value is None or pd.isna(value):
        return default
    return int(value)


def build_link(row, cross_tables):
    functional_class = integer(row.FC)
    from_node = integer(row.AN)
    to_node = integer(row.BN)


    return TCHCLink(
        link_identifier=integer(row.HWYCOV0_ID),
        link_name=str(row.NM or ""),
        length_feet=float(row.length_feet),
        functional_class=functional_class,
        high_occupancy_vehicle_class=integer(row.HOV, 1),
        median_type=integer(row.MED, 1),
        directionality=2 if row.WAY in TWO_WAY_CODES else 1,
        station_identifier=integer(row.COSTAT),
        project_identifier=integer(row.PROJ),
        is_rural=bool(row.is_rural),
        from_node_identifier=from_node,
        to_node_identifier=to_node,
        speed=integer(row.SPD),
        alt_speed=integer(row.ASPD),
        lane_count_by_period_and_direction=[
            [integer(row.ABLNA), integer(row.BALNA)],
            [integer(row.ABLNMD), integer(row.BALNMD)],
            [integer(row.ABLNP), integer(row.BALNP)],
        ],
        auxiliary_lane_count_by_direction=[integer(row.ABAU), integer(row.BAAU)],
        planned_lane_capacity_by_direction=[integer(row.ABPLC), integer(row.BAPLC)],
        cross_street_functional_class_by_direction=[
            cross_street_class(cross_tables, to_node, integer(row.HWYCOV0_ID), row.NM),
            cross_street_class(cross_tables, from_node, integer(row.HWYCOV0_ID), row.NM),
        ],
        control_type_by_direction=[integer(row.ABCNT), integer(row.BACNT)],
        through_lane_count_by_direction=[integer(row.ABTL), integer(row.BATL)],
        right_turn_lane_count_by_direction=[integer(row.ABRL), integer(row.BARL)],
        left_turn_lane_count_by_direction=[integer(row.ABLL), integer(row.BALL)],
        green_cycle_value_by_direction=[integer(row.ABGC), integer(row.BAGC)],
    )


def select_links(links, link_ids, recompute_all, treat_zero_as_missing):
    in_domain = (links["FC"] >= 1) & (links["FC"] <= 10)
    if recompute_all:
        return in_domain

    two_way = two_way_mask(links)
    forward, reverse = OUTPUT_FIELDS_BY_DIRECTION
    selected = (links["FC"] != 1) & links[list(forward)].isna().any(axis=1)
    selected |= two_way & (links["FC"] != 1) &  links[list(reverse)].isna().any(axis=1)
    # ignore freeways w/ null TX column unless control present
    selected |= (
            (links["FC"] == 1) 
            & (
                # same check as above excluding TX columns
                links[
                    list(
                        set(forward) - {
                            f"ABTX{suffix}" 
                            for suffix in set(
                                sfx for target in TCHC_PERIOD_TARGETS 
                                for sfx in target
                            )
                        }
                    )
                ].isna().any(axis=1) 
                | (links["ABCNT"] != 0)
            )
        )
    selected |= (
            two_way 
            & (links["FC"] == 1) 
            & (
                # same check as above excluding TX columns
                links[
                    list(
                        set(reverse) - {
                            f"BATX{suffix}" 
                            for suffix in set(
                                sfx for target in TCHC_PERIOD_TARGETS 
                                for sfx in target
                            )
                        }
                    )
                ].isna().any(axis=1) 
                | (links["BACNT"] != 0)
            )
        )

    if treat_zero_as_missing:
        selected |= ((links["FC"] != 1) & (links[list(forward)] == 0).any(axis=1))
        selected |= two_way & ((links["FC"] != 1) & (links[list(reverse)] == 0).any(axis=1))

        # ignore freeways w/ TX column = 0 unless control present
        selected |= (
            (links["FC"] == 1) 
            & (
                # same check as above excluding TX columns
                (links[
                    list(
                        set(forward) - {
                            f"ABTX{suffix}" 
                            for suffix in set(
                                sfx for target in TCHC_PERIOD_TARGETS 
                                for sfx in target
                            )
                        }
                    )
                ] == 0).any(axis=1) 
                | (links["ABCNT"] != 0)
            )
        )
        selected |= (
            two_way 
            & (links["FC"] == 1) 
            & (
                # same check as above excluding TX columns
                (links[
                    list(
                        set(reverse) - {
                            f"BATX{suffix}" 
                            for suffix in set(
                                sfx for target in TCHC_PERIOD_TARGETS 
                                for sfx in target
                            )
                        }
                    )
                ] == 0).any(axis=1) 
                | (links["BACNT"] != 0)
            )
        )
        
    selected &= (~links["FC"].isin([10,12,99])) # remove centroid connectors, bus/walk/transfer links
    if link_ids:
        selected |= links["HWYCOV0_ID"].isin(link_ids)
    return in_domain & selected


def compute(links, selected, context, cross_tables):
    """Return a copy of links with TCHC values updated only for selected links."""
    results = links.copy()
    selected_links = links[selected]
    for index, row in zip(selected_links.index, selected_links.itertuples(index=False)):
        link = build_link(row, cross_tables)
        apply_tchc(link, context)
        record = {"HWYCOV0_ID": link.link_identifier}
        for attribute, period_index, direction_index, name in OUTPUT_FIELDS:
            # one-way links never populate direction 1, so leave those fields alone
            if direction_index == 1 and link.directionality == 1:
                continue
            value = getattr(link, attribute)[period_index][direction_index]
            if attribute in (
                "period_capacity_by_period_and_direction",
                "intersection_capacity_by_period_and_direction",
            ):
                value = adjusted_capacity(value, name, context.time_period_adjustments)
            record[name] = value
        for attribute, direction_index, name in DIRECTIONAL_OUTPUT_FIELDS:
            if direction_index == 1 and link.directionality == 1:
                continue
            value = getattr(link, attribute)[direction_index]
            # unresolved for controls with no lookup, and for per-lane capacity off freeways
            if value is not None:
                record[name] = value
        for name, value in record.items():
            results.at[index, name] = value
    return results


def write_report(path, results, links):
    stored = links.set_index("HWYCOV0_ID")
    columns = [name for name in results.columns if name != "HWYCOV0_ID"]
    report = results.set_index("HWYCOV0_ID")
    report = pd.concat([
        report.assign(status="computed"),
        stored.loc[report.index, columns].assign(status="original")
        ]).reset_index().set_index(
            ['HWYCOV0_ID','status']
        ).sort_index(ascending=[True, False])
    report.to_csv(path)


# ------------------------------------------------------------------
# Tool
# ------------------------------------------------------------------

class RunTCHC(_m.Tool()):

    path = _m.Attribute(str)
    source = _m.Attribute(str)
    station_file = _m.Attribute(str)
    gc_file = _m.Attribute(str)
    link_id_file = _m.Attribute(str)
    managed_lane_capacity_rate = _m.Attribute(float)
    freeway_capacity_rate = _m.Attribute(float)
    time_period_adjustments = _m.Attribute(bool)
    recompute_all = _m.Attribute(bool)
    treat_zero_as_missing = _m.Attribute(bool)
    dry_run = _m.Attribute(bool)

    tool_run_msg = ""

    @_m.method(return_type=str)
    def tool_run_msg_status(self):
        return self.tool_run_msg

    def __init__(self):
        self._log = []
        project_dir = _dir(_m.Modeller().desktop.project.path)
        self.path = _dir(project_dir)
        self.source = ""
        self.station_file = ""
        self.gc_file = ""
        self.link_id_file = ""
        self.managed_lane_capacity_rate = 1.0
        self.freeway_capacity_rate = 1.0
        self.time_period_adjustments = True
        self.recompute_all = False
        self.treat_zero_as_missing = False
        self.dry_run = False
        self.attributes = [
            "path", "source", "station_file", "gc_file", "link_id_file", 
            "managed_lane_capacity_rate", "freeway_capacity_rate", "time_period_adjustments",
            "recompute_all", "treat_zero_as_missing", "dry_run",
        ]

    def page(self):
        pb = _m.ToolPageBuilder(self)
        pb.title = "Run TCHC"
        pb.description = """
        <div style="text-align:left">
            Recompute roadway capacity, travel time and intersection delay for the
            TNED highway network and write the results back into the input geodatabase.
            <br><br>
            Links are processed when any TCHC output field is empty, or when the link
            is listed in the link ID file. The following fields are updated, for each of
            the five time periods and both directions:
            <ul>
                <li>CP - final hourly capacity scaled to the period</li>
                <li>CX - intersection approach capacity</li>
                <li>CH - final hourly capacity</li>
                <li>TM - link time in minutes</li>
                <li>TX - intersection delay time</li>
            </ul>
            GC (green-to-cycle ratio) and PLC (per-lane capacity) are also written, per
            direction, wherever TCHC resolves them from its lookup tables.
            Updates are applied in place by HWYCOV0_ID, preserving existing
            non-output schema and field types.
            <br><br>
            Run this before Import network.
        </div>
        """
        pb.branding_text = "- SANDAG - Import"

        if self.tool_run_msg != "":
            pb.tool_run_status(self.tool_run_msg_status)

        pb.add_select_file("path", window_type="directory", file_filter="",
                           title="Scenario directory:")
        pb.add_select_file("source", window_type="directory", file_filter="",
                           title="Source gdb:", note="Default is the single *.gdb in the input directory")
        pb.add_select_file("station_file", window_type="file", file_filter="",
                           title="Count station hourly percentage file:")
        pb.add_select_file("gc_file", window_type="file", file_filter="*.csv",
                           title="Green-to-cycle ratio file:")
        pb.add_select_file("link_id_file", window_type="file", file_filter="*.csv",
                           title="Link ID list (optional):",
                           note="HWYCOV0_ID values to recompute regardless of stored values")

        pb.add_text_box("managed_lane_capacity_rate", size=8, title="Managed lane capacity rate:")
        pb.add_text_box("freeway_capacity_rate", size=8, title="Freeway capacity rate:")

        pb.add_checkbox("time_period_adjustments", title=" ", label="Apply extra time period capacity adjustments")
        pb.add_checkbox("recompute_all", title=" ", label="Recompute every link")
        pb.add_checkbox("treat_zero_as_missing", title=" ", label="Treat stored zeroes as missing values")
        pb.add_checkbox("dry_run", title=" ", label="Do not write results to the geodatabase")

        return pb.render()

    def run(self):
        self.tool_run_msg = ""
        try:
            self(path=self.path, source=self.source, station_file=self.station_file,
                 gc_file=self.gc_file, link_id_file=self.link_id_file,
                 managed_lane_capacity_rate=self.managed_lane_capacity_rate,
                 freeway_capacity_rate=self.freeway_capacity_rate,
                 time_period_adjustments=self.time_period_adjustments,
                 recompute_all=self.recompute_all,
                 treat_zero_as_missing=self.treat_zero_as_missing,
                 dry_run=self.dry_run)
            self.tool_run_msg = _m.PageBuilder.format_info("Run TCHC complete", escape=False)
        except Exception as error:
            self.tool_run_msg = _m.PageBuilder.format_exception(error, _traceback.format_exc())
            raise

    def __call__(self, path="", source="", station_file="", gc_file="", link_id_file="",
                 managed_lane_capacity_rate=0.0, freeway_capacity_rate=0.0,
                 time_period_adjustments=None,
                 am_hours=DEFAULT_AM_HOURS, md_hours=DEFAULT_MD_HOURS, pm_hours=DEFAULT_PM_HOURS,
                 recompute_all=False, treat_zero_as_missing=False, dry_run=False):
        self._log = []
        self.path = path or self.path
        self.recompute_all = recompute_all
        self.treat_zero_as_missing = treat_zero_as_missing
        self.dry_run = dry_run

        load_properties = _m.Modeller().tool("sandag.utilities.properties")
        props = load_properties(_join(self.path, "conf", "sandag_abm.properties"))

        self.source = source or self._default_source()
        self.station_file = resolve_path(self.path, station_file or props.get("tchc.station.file", ""))
        self.gc_file = resolve_path(self.path, gc_file or props.get("tchc.gc.file", _join("input", "gc.csv")))
        self.link_id_file = resolve_path(self.path, link_id_file or props.get("tchc.link.list.file", ""))
        self.report_file = resolve_path(
            self.path, 
            f"tchc_report_{datetime.datetime.now().isoformat(timespec='seconds',sep='_').replace(':','')}.csv")
        self.managed_lane_capacity_rate = float(
            managed_lane_capacity_rate or props.get("tchc.managed.lane.capacity.rate", 1.0))
        self.freeway_capacity_rate = float(
            freeway_capacity_rate or props.get("tchc.freeway.capacity.rate", 1.0))
        self.time_period_adjustments = bool(
            props.get("tchc.time.period.adjustments", True)
            if time_period_adjustments is None else time_period_adjustments)

        if not self.station_file:
            raise Exception("No count station file given and tchc.station.file is not set")
        for name, file_path in [("count station", self.station_file), ("green-to-cycle", self.gc_file)]:
            if not os.path.exists(file_path):
                raise Exception("Missing %s file '%s'" % (name, file_path))

        attributes = OrderedDict([
            ("self", str(self)),
            ("path", self.path),
            ("source", self.source),
            ("station_file", self.station_file),
            ("gc_file", self.gc_file),
            ("link_id_file", self.link_id_file),
            ("managed_lane_capacity_rate", self.managed_lane_capacity_rate),
            ("freeway_capacity_rate", self.freeway_capacity_rate),
            ("time_period_adjustments", self.time_period_adjustments),
            ("recompute_all", self.recompute_all),
            ("dry_run", self.dry_run),
        ])
        with _m.logbook_trace("Run TCHC", attributes=attributes):
            try:
                result = self.execute(am_hours, md_hours, pm_hours)
            finally:
                self.log_report()
        return result

    def _default_source(self):
        candidates = _glob.glob(_join(self.path, "input", "*.gdb"))
        if len(candidates) > 1:
            raise Exception("Multiple *.gdb files found in the input directory")
        if not candidates:
            raise Exception("No *.gdb file found in the input directory")
        return candidates[0]

    def execute(self, am_hours, md_hours, pm_hours):
        links = read_links(self.source)
        self._log.append({"type": "text", "content": "Read %s links from %s" % (len(links), LINK_LAYER)})

        nodes = read_layer(self.source, NODE_LAYER)
        rural = read_layer(self.source, RURAL_LAYER)
        unknown = set(links["AN"]) | set(links["BN"])
        if "HNODE" in nodes.columns:
            unknown -= set(pd.to_numeric(nodes["HNODE"], errors="coerce").fillna(0).astype("int64"))
        if unknown:
            self._log.append({
                "type": "text",
                "content": "%s node IDs referenced by %s are absent from %s" % (
                    len(unknown), LINK_LAYER, NODE_LAYER)})

        rural_geom = rural.union_all()
        midpoints = links.geometry.interpolate(0.5, normalized=True)
        links["is_rural"] = midpoints.within(rural_geom)
        links["length_feet"] = length_feet(links)
        if "ASPD" not in links.columns:
            links["ASPD"] = 0

        green_cycle = load_green_cycle_lookups(self.gc_file)
        station_factors = load_station_peak_period_factors(
            self.station_file, int(links["COSTAT"].max() or 0) + 1, am_hours, md_hours, pm_hours)
        context = build_context(
            links, station_factors, green_cycle,
            self.managed_lane_capacity_rate, self.freeway_capacity_rate,
            self.time_period_adjustments)
        cross_tables = build_cross_street_classes(links)

        # check all entries have non-null values for REQUIRED_INPUT_COLUMNS
        incomplete_inputs = list()
        for col in REQUIRED_AB_COLUMNS:
            if links.loc[links['FC'] != 99, col].isna().any():
                self._log.append({
                    "type": "text",
                    "content": "Column %s contains missing values at HWYCOV0_ID(s) %s" % (
                        col, 
                        ", ".join(map(str, links.loc[(links['FC'] != 99) & links[col].isna(), "HWYCOV0_ID"]))
                    )
                })
                incomplete_inputs.append(col)
        for col in REQUIRED_BA_COLUMNS:
            if (links[col].isna() & two_way_mask(links) & (links['FC'] != 99)).any():
                self._log.append({
                    "type": "text",
                    "content": "Column %s contains missing values at HWYCOV0_ID(s) %s" % (
                        col, 
                        ", ".join(map(str, 
                                      links.loc[
                                          links[col].isna() 
                                          & two_way_mask(links) 
                                          & (links['FC'] != 99), "HWYCOV0_ID"]
                                    )
                                )
                    )
                })
                incomplete_inputs.append(col)
        if incomplete_inputs:
            self._log.append({
                "type": "text",
                "content": "Columns with incomplete inputs: %s" % ", ".join(set(incomplete_inputs))
            })
            raise ValueError("Incomplete input columns detected. Check TCHC Report in Modeller Logbook for additional details.")

        assert links.loc[links["FC"] !=99,"HWYCOV0_ID"].is_unique, "HWYCOV0_ID column must have unique values"

        # populate travel times for links with FC 10, 12, or 99
        self.extra_link_travel_times(links)

        selected = select_links(
            links, load_link_ids(self.link_id_file), self.recompute_all, self.treat_zero_as_missing)
        self._log.append({
            "type": "text",
            "content": "Selected %s of %s links for recalculation" % (int(selected.sum()), len(links))})
        if self.recompute_all:
            edited_message = "All selected links were edited (recompute_all=True)"
        else:
            selected_ids = list(map(str, links.loc[selected, "HWYCOV0_ID"].tolist()))
            edited_message = "Edited HWYCOV0_ID(s): %s" % (", ".join(selected_ids) if selected_ids else "(none)")
        self._log.append({"type": "text", "content": edited_message})

        results = compute(links, selected, context, cross_tables)
        if not selected.any():
            self._log.append({"type": "text", "content": "No links to update"})
            return 0


        if self.dry_run:
            self._log.append({"type": "text", "content": "Dry run: the geodatabase was not modified"})
            output_columns = ["HWYCOV0_ID", 
                              "FC", 
                              "NM", 
                              "ABCNT", 
                              "BACNT", 
                              "DIR", 
                              "HOV", 
                              "MED", 
                              "COSTAT", 
                              "ABLNEA", 
                              "ABLNA", 
                              "ABLNMD", 
                              "ABLNDP", 
                              "ABLNEV",
                              "ABTL",
                              "ABRL",
                              "ABLL"
                            ] + WRITABLE_OUTPUT_FIELDS
            write_report(self.report_file, results.loc[selected, results.columns.isin(output_columns)], links)
            self._log.append({"type": "text", "content": "Wrote report to %s" % self.report_file})
            return 0
        updated, backend = write_links(self.source, results, selected)
        self._log.append({
            "type": "text",
            "content": "Updated %s recalculated links in %s in %s using %s in-place edits"
            % (updated, LINK_LAYER, self.source, backend)})
        return 0 # FIXME get actual num changed records

    def extra_link_travel_times(self, links):
        extra_links = links['FC'].isin([10,12,99])
        links.loc[
            extra_links,
            [f"ABTM{tod}" for tod in ["EA","A","MD","P","EV"]]
        ] = links.loc[
                    extra_links,
                    "length_feet"
        ] / FEET_PER_MILE / links.loc[
                    extra_links,
                    "SPD"
        ] * 60
        self._log.append({
            "type": "text", 
            "content": f"Calculated {len(links.loc[extra_links])} extra link travel times for ABTM"
            })

        links.loc[
            extra_links & two_way_mask(links),
            [f"BATM{tod}" for tod in ["EA","A","MD","P","EV"]]
        ] = links.loc[
                    extra_links & two_way_mask(links),
                    "length_feet"
        ] / FEET_PER_MILE / links.loc[
                    extra_links & two_way_mask(links),
                    "SPD"
        ] * 60
        self._log.append({
            "type": "text", 
            "content": f"Calculated {len(links.loc[extra_links & two_way_mask(links)])} extra link travel times for BATM"
            })

    def log_report(self):
        report = _m.PageBuilder(title="Run TCHC report")
        for item in self._log:
            report.add_html("<div style='margin-left:20px'>%s</div><br><br>" % item["content"])
        _m.logbook_write("Run TCHC report", report.render())
