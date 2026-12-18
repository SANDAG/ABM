"""
Allow CVM to read resident ActivitySim outputs written as parquet.

CVM reads final_households, final_tours and final_persons from output/resident.
When the resident model writes parquet, ActivitySim falls back from the .csv
filename in settings.yaml to the .parquet file. ActivitySim writes parquet with
the table index (household_id, tour_id, person_id) stored as the pandas index,
so pd.read_parquet returns it as the index rather than a column, and the
index_col check in read_from_table_info fails. Here the index is turned back
into a column, which matches the csv layout.

This module is imported with the other extensions, so the patch is applied in
every process, including multiprocess workers.
"""

from __future__ import annotations

from activitysim.core import input as asim_input


def index_to_column(df):
    """
    Turn the named index into a column. Some tables (e.g. persons) also
    carry the index as a regular column; that copy is kept and the index
    is dropped, since reset_index cannot insert a duplicate column.
    """
    if df.index.name in df.columns:
        df = df.reset_index(drop=True)
    elif df.index.name is not None:
        df = df.reset_index()
    return df


if not getattr(asim_input.read_input_file, "_cvm_parquet_index_patch", False):
    _read_input_file = asim_input.read_input_file

    def read_input_file(filepath, *args, **kwargs):
        df = _read_input_file(filepath, *args, **kwargs)
        if str(filepath).endswith(".parquet"):
            df = index_to_column(df)
        return df

    read_input_file._cvm_parquet_index_patch = True
    asim_input.read_input_file = read_input_file
