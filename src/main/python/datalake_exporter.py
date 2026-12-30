import datetime
import glob
import json
import os
import re
import socket
import sys
from io import BytesIO

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import yaml
from azure.storage.blob import ContainerClient


def connect_to_Azure(env):
    """
    Check if Azure Storage SAS Tokens are properly configured in local machine's environment.
        Return a list of Azure ContainerClients (one per configured token that connected
        successfully) and a boolean indicating at least one cloud connection was made.
        If none connect, pass argument back to write_to_datalake to only write outputs locally.

    Include stand-in path_override parameter for future config options
    """
    if env == "dev":
        token_vars = [
            "AZURE_STORAGE_SAS_TOKEN_DEV",
            "AZURE_STORAGE_SAS_TOKEN_DS_DEV_SHARED",
        ]
    else:
        token_vars = [
            "AZURE_STORAGE_SAS_TOKEN_PROD",
            "AZURE_STORAGE_SAS_TOKEN_DS_PROD_SHARED",
        ]

    containers = []
    for token_var in token_vars:
        try:
            sas_url = os.environ[token_var]
            container = ContainerClient.from_container_url(sas_url)
            container.get_account_information()
            print(f"datalake exporter connected to Azure container ({token_var})")
            containers.append(container)
        except KeyError as e:
            error_statement = (
                f"{e}: datalake exporter could not find SAS_Token in environment\n"
            )
            print(error_statement, "\n", file=sys.stderr)
        except Exception as e:
            error_statement = f"""
                {e}: datalake exporter had issue connecting to Azure container using SAS_Token in environment,
                token likely malconfigured"""
            print(error_statement, "\n", file=sys.stderr)
    return len(containers) > 0, containers


def build_blob_path(*parts):
    """Build Azure blob path using forward slashes, filtering out empty strings."""
    return "/".join(filter(None, parts))


def get_scenario_metadata(output_path):
    """
    get scenario's guid (globally unique identifier) and other metadata
    """
    datalake_metadata_path = os.path.join(output_path, "datalake_metadata.yaml")
    with open(datalake_metadata_path, "r") as stream:
        metadata = yaml.safe_load(stream)
    if "release_path" in metadata:
        version_match = re.search(r"version_(\d+_\d+)_\d+", metadata["release_path"])
        if version_match:
            metadata["release_version"] = f"abm_{version_match.group(1)}_0"
        else:
            metadata["release_version"] = "misc"
    else:
        metadata["release_version"] = "misc"

    return metadata


def get_model_metadata(model, output_path):
    metadata = {
        "asim_branch_name": "",
        "asim_commit_hash": "",
        "abm_branch_name": "",
        "abm_commit_hash": "",
        "constants": {},
        "prefix": "final_",
    }
    model_metadata_path = os.path.join(output_path, model, "model_metadata.yaml")
    try:
        with open(model_metadata_path, "r") as stream:
            new_metadata = yaml.safe_load(stream)
            metadata.update(new_metadata)
    except FileNotFoundError:
        pass
    return metadata


def create_scenario_df(ts, EMME_metadata, parent_dir_name, output_path):
    """
    create a metadata dataframe containing the git commit, branch, model run timestamp, guid,
    and input data dir.

    Parameters
    ----------
    input_dir: str
       path to the input directory (crop or full)
    guid: str
        unique identifier for model run
    now: str
       timestamp

    Returns
    -------
    metadata_df : pandas.DataFrame
        description of the model run and columns (guid and model run
        timestamp) to join tables (e.g. persons and trips) in a given model run.
    """

    machine_name = socket.gethostname()

    # repo branch name and commit hash: abm3
    abm_git_path = os.path.abspath(os.path.join(output_path, "..", "git_info.yaml"))
    if os.path.isfile(abm_git_path):
        with open(abm_git_path, "r") as stream:
            abm_git_info = yaml.safe_load(stream)
            abm_git_info["commit"] = abm_git_info["commit"][:7]
    else:
        abm_git_info = {"branch": "", "commit": ""}

    metadata = {
        "scenario_name": [EMME_metadata["scenario_title"]],
        "scenario_yr": [EMME_metadata["scenario_year"]],
        "login_name": [EMME_metadata["username"]],
        "machine_name": [machine_name],
        "abm_branch_name": [abm_git_info["branch"]],
        "abm_commit_hash": [abm_git_info["commit"]],
        "scenario_id": [EMME_metadata["scenario_id"]],
        "scenario_guid": [EMME_metadata["scenario_guid"]],
        "main_directory": [EMME_metadata["main_directory"]],
        "datalake_path": [
            build_blob_path(
                "bronze/abm3", EMME_metadata["release_version"], parent_dir_name
            )
        ],
        "select_link": [EMME_metadata["select_link"]],
        "sample_rate": [EMME_metadata["sample_rate"]],
        "network_path": [EMME_metadata["network_path"]],
        "landuse_path": [EMME_metadata["landuse_path"]],
        "release_path": [EMME_metadata["release_path"]],
    }

    meta_df = pd.DataFrame(metadata)

    # add the timestamp as a new column to the DataFrame
    meta_df["scenario_ts"] = pd.to_datetime(ts)

    return meta_df


def create_model_metadata_df(model, model_metadata):
    metadata = {
        "model": [model],
        "asim_branch_name": [model_metadata["asim_branch_name"]],
        "asim_commit_hash": [model_metadata["asim_commit_hash"]],
        "abm_branch_name": [model_metadata["abm_branch_name"]],
        "abm_commit_hash": [model_metadata["abm_commit_hash"]],
    }

    meta_df = pd.DataFrame(metadata)

    return meta_df


def check_root(container):
    url = container.url
    path = url.split(".net/")[-1].split("?")[0]
    parts = path.split("/")
    # If URL is just bronze, abm3 prefix will need to be added
    needs_prefix = len(parts) == 1

    base_prefix = "abm3" if needs_prefix else ""
    return base_prefix


def read_parquet_output(file) -> pa.Table:
    """
    Read a parquet model output with pyarrow, keeping column types as written.

    ActivitySim stores the table index (e.g. trip_id) as a column plus pandas
    metadata. When the index name is also a regular column (e.g. persons), the
    index is stored again as an unnamed __index_level_N__ column; drop that
    duplicate. The pandas metadata is removed so every field is a plain column.
    """
    table = pq.read_table(file)
    index_copies = [c for c in table.column_names if c.startswith("__index_level_")]
    if index_copies:
        table = table.drop(index_copies)
    return table.replace_schema_metadata(None)


def add_scenario_columns_arrow(table: pa.Table, scenario_ts, scenario_id, model=None):
    """
    Add scenario_ts, scenario_id (and model, if given) to a pyarrow Table read from a
    parquet output, matching the columns added to csv outputs. Columns already in the
    table are replaced.
    """
    n = table.num_rows
    new_columns = {
        "scenario_ts": pa.array(np.full(n, np.datetime64(scenario_ts, "ns"))),
        "scenario_id": pa.array(np.full(n, scenario_id, dtype=np.int64)),
    }
    if model is not None:
        # build as a one-value dictionary then cast, which is much faster than
        # creating n python strings
        new_columns["model"] = pa.DictionaryArray.from_arrays(
            pa.array(np.zeros(n, dtype=np.int8)), pa.array([model])
        ).cast(pa.string())
    for col_name, values in new_columns.items():
        if col_name in table.column_names:
            table = table.drop([col_name])
        table = table.append_column(col_name, values)
    return table


def export_table(
    table,
    name: str,
    model: str = "",
    abm_release_version: str = "",
    parent_dir_name: str = "",
    container: ContainerClient = None,
):
    model_output_file = name + ".parquet"

    root_directory = check_root(container)

    base_blob_path = build_blob_path(
        root_directory, abm_release_version, parent_dir_name
    )
    if model == "":
        lake_file_name = "/".join([base_blob_path, model_output_file])
    else:
        lake_file_name = "/".join([base_blob_path, model, model_output_file])

    parquet_file = BytesIO()
    if isinstance(table, pa.Table):
        pq.write_table(table, parquet_file)
    else:
        table.to_parquet(parquet_file, engine="pyarrow")

    # change the stream position back to the beginning after writing
    parquet_file.seek(0)

    t0 = datetime.datetime.now()
    container.upload_blob(name=lake_file_name, data=parquet_file)
    print(
        "Write to Data Lake: %s/%s took %s to write to Azure"
        % (model, name, str(datetime.datetime.now() - t0))
    )


def write_manifest(
    release_version: str,
    parent_dir_name: str,
    container: ContainerClient,
    manifest: dict,
):
    """
    Write a JSON manifest file summarizing the upload run to the datalake.
    """

    # manifest["status"] = "failure" if manifest["errors"] else "success"
    # Root directory will either be empty or abm3 depending on whether it is included in the SAS token - check and adjust blob path accordingly
    root_directory = check_root(container)

    lake_file_name = build_blob_path(
        root_directory,
        "_manifest/pending",
        release_version,
        f"upload_{parent_dir_name}.json",
    )
    manifest["timing"]["manifest_uploaded_at"] = datetime.datetime.now(
        datetime.timezone(datetime.timedelta(hours=-8))
    ).isoformat()
    container.upload_blob(
        name=lake_file_name, data=json.dumps(manifest, indent=2).encode("utf-8")
    )
    # print(f"Manifest written to {lake_file_name} with status: {manifest['status']}")


def write_to_datalake(output_path, models, exclude, env, container):
    root_directory = check_root(container)

    # --- initialize manifest ---
    manifest = {
        # Initialize with empty values, to be filled in throughout the upload process
        "batch_id": None,
        "base_path": None,
        "environment": env,
        "timing": {
            "load_start_at": datetime.datetime.now(
                datetime.timezone(datetime.timedelta(hours=-8))
            ).isoformat(),
            "load_end_at": None,
            "manifest_uploaded_at": None,
        },
        # TODO: Consider adding file summary in future
        # "file_summary": {
        #     "success_count": 0,
        #     "expected"
        # }
    }

    for model, relpath, is_asim in models:
        if is_asim:
            model_metadata = get_model_metadata(model, output_path)
            prefix = model_metadata["prefix"]
        elif model == "CVM" or model == "HTM":
            prefix = "final_"
        else:
            prefix = ""
        files = glob.glob(os.path.join(output_path, relpath, model, prefix + "*"))
        if not files:
            print(("%s has no output files" % model), file=sys.stderr)

    now = datetime.datetime.now()
    EMME_metadata = get_scenario_metadata(output_path)
    release_version = EMME_metadata["release_version"]

    if "scenario_id" not in EMME_metadata:
        print("No scenario id found in metadata file", file=sys.stderr)
        return
    parent_dir_name = (
        str(EMME_metadata["scenario_title"])
        + "__"
        + str(EMME_metadata["username"])
        + "__"
        + str(EMME_metadata["scenario_id"])
    )

    scenario_df = create_scenario_df(now, EMME_metadata, parent_dir_name, output_path)
    export_table(
        scenario_df, "scenario", "", release_version, parent_dir_name, container
    )

    # Add uuid to batch to identify each batch
    manifest["batch_id"] = EMME_metadata["scenario_guid"]
    # Extract version number and normalize to major release (e.g., "abm_15_3_0" or "abm_15_4_0")

    manifest["base_path"] = "/".join([release_version, parent_dir_name])

    for model, relpath, is_asim in models:
        if is_asim:
            model_metadata = get_model_metadata(model, output_path)
            prefix = model_metadata["prefix"]
            model_metadata_df = create_model_metadata_df(model, model_metadata)
            export_table(
                model_metadata_df,
                "model_metadata",
                model,
                release_version,
                parent_dir_name,
                container,
            )
            constants_df = pd.json_normalize(model_metadata["constants"], sep="__")
            export_table(
                constants_df,
                "constants",
                model,
                release_version,
                parent_dir_name,
                container,
            )
        elif model == "CVM" or model == "HTM":
            prefix = "final_"
        else:
            prefix = ""

        files = glob.glob(os.path.join(output_path, relpath, model, prefix + "*"))
        for file in files:
            if os.path.basename(file) in exclude:
                continue
            name, ext = os.path.splitext(os.path.basename(file))
            if prefix != "":
                name = name.split(prefix)[1]

            add_model_column = is_asim or model == "CVM" or model == "HTM"

            # csv and parquet outputs get the scenario columns added here and are
            # uploaded as parquet; any other file type is uploaded as-is
            if ext == ".csv":
                table = pd.read_csv(file, low_memory=False)

                table["scenario_ts"] = pd.to_datetime(now)
                table["scenario_id"] = EMME_metadata["scenario_id"]
                if add_model_column:
                    table["model"] = model
                table.replace(
                    "", None, inplace=True
                )  # replace empty strings with None - otherwise conversion error for boolean types

                export_table(
                    table, name, model, release_version, parent_dir_name, container
                )
            elif ext == ".parquet":
                # read with pyarrow (not pandas) so column types are kept as written
                table = add_scenario_columns_arrow(
                    read_parquet_output(file),
                    now,
                    EMME_metadata["scenario_id"],
                    model if add_model_column else None,
                )
                export_table(
                    table, name, model, release_version, parent_dir_name, container
                )
            else:
                with open(file, "rb") as data:
                    if model == "":
                        lake_file_name = build_blob_path(
                            root_directory, release_version, parent_dir_name, name + ext
                        )
                    else:
                        lake_file_name = build_blob_path(
                            root_directory,
                            release_version,
                            parent_dir_name,
                            model,
                            name + ext,
                        )
                    container.upload_blob(name=lake_file_name, data=data)

    report_path = os.path.join(os.path.split(output_path)[0], "report")

    other_files = [
        EMME_metadata["properties_path"],
        os.path.join(output_path, "skims", "traffic_skims_MD.omx"),
        os.path.abspath(os.path.join(output_path, "..", "input", "zone_term.csv")),
        os.path.abspath(os.path.join(output_path, "..", "input", "trlink.csv")),
        os.path.join(output_path, "bikeMgraLogsum.csv"),
        os.path.join(report_path, "walkMgrasWithin45Min_AM.csv"),
        os.path.join(report_path, "walkMgrasWithin45Min_MD.csv"),
    ]

    for file in other_files:
        try:
            with open(file, "rb") as data:
                lake_file_name = build_blob_path(
                    root_directory,
                    release_version,
                    parent_dir_name,
                    os.path.basename(file),
                )
                container.upload_blob(name=lake_file_name, data=data)
        except (FileNotFoundError, KeyError):
            print(("%s not found" % file), file=sys.stderr)
    # upload validation files to datalake validation folder
    validation_files = [
        os.path.join(
            output_path,
            "..",
            "analysis",
            "validation",
            "vis_worksheet - allclass_worksheet.csv",
        ),
        os.path.join(
            output_path,
            "..",
            "analysis",
            "validation",
            "vis_worksheet - board_worksheet.csv",
        ),
        os.path.join(
            output_path,
            "..",
            "analysis",
            "validation",
            "vis_worksheet - fwy_worksheet.csv",
        ),
        os.path.join(
            output_path,
            "..",
            "analysis",
            "validation",
            "vis_worksheet - truck_worksheet.csv",
        ),
        os.path.join(
            output_path,
            "..",
            "analysis",
            "validation",
            "vis_worksheet - regional_vmt.csv",
        ),
    ]

    for file in validation_files:
        try:
            with open(file, "rb") as data:
                lake_file_name = build_blob_path(
                    root_directory,
                    release_version,
                    parent_dir_name,
                    "validation",
                    os.path.basename(file),
                )
                container.upload_blob(name=lake_file_name, data=data)
        except (FileNotFoundError, KeyError):
            print(("%s not found" % file), file=sys.stderr)

    # Update manifest timestamp for completion of upload process
    manifest["timing"]["load_end_at"] = datetime.datetime.now(
        datetime.timezone(datetime.timedelta(hours=-8))
    ).isoformat()

    write_manifest(release_version, parent_dir_name, container, manifest)


output_path = sys.argv[1]
env = sys.argv[2]
models = [
    ("resident", "", True),
    ("airport.CBX", "", True),
    ("airport.SAN", "", True),
    ("crossborder", "", True),
    ("visitor", "", True),
    ("CVM", "", False),
    ("HTM", "", False),
    ("report", "..", False),
]
exclude = ["final_pipeline.h5", "final_pipeline"]
# database = "abm_15_3_0"  # Will need to move release version outside, retain database for now to avoid refactor of blob paths in datalake

cloud_bool, containers = connect_to_Azure(env)
if not cloud_bool:
    sys.exit(1)

for container in containers:
    write_to_datalake(output_path, models, exclude, env, container)
