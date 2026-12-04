# Roadway Capacity Calculator Tool

The **Import -> Run TCHC** tool in Emme Modeller recalculates roadway capacity, free-flow travel time and intersection delay from the scenario's network coding. TCHC stands for Transportation Coverage Highway Capacity. Use the tool after changing lanes, speeds, or intersection controls so that the network import can use refreshed values for traffic assignment.

The [Networks](../networks.md) page describes the input geodatabase and its attributes.

## GeoPandas Installation

The TCHC Tool makes use of the Python library [GeoPandas](https://geopandas.org/en/stable/) and must therefore be installed under the EMME Python environment. Installing with a plain `pip install geopandas` command will bring in the latest version of GeoPandas with its own set of required dependencies that are not compatible with the EMME Python environment and hence will break the EMME toolboxes. Installing a specific, compatible version of GeoPandas is therefore required, which can be done by running the following command in a Command Prompt opened as administrator:

`"C:\Program Files\Bentley\OpenPaths\EMME 25.00.01\Python311\python.exe" -m pip install --no-deps geopandas==1.1.3`

_Note that **python.exe** above may be different depending on EMME version and installation path._

## Workspace Preparation

Work with a copy of the scenario's input network geodatabase. The tool's normal run writes results to that geodatabase, though preview mode lets you review calculations first.

You will need:

- An ABM3 scenario with the run_tchc.py EMME toolbox installed.
- The scenario's network geodatabase, normally `input/EMMEOutputs.gdb`. It must contain `TNED_HwyNet`, `TNED_HwyNodes` and `RuralZone`. See the [geodatabase overview](../networks.md#emme-outputs-file-geodatabase) and the [roadway link attributes](../networks.md#tned-roadway-network-links-feature-class).
- A count-station hourly percentage file, normally `input/sta.hrpct`, and a green-to-cycle ratio lookup file, normally `input/gc.csv`. Within the tool's user interface, blank file selector fields use the paths configured in the scenario's `conf/sandag_abm.properties` file.

## Network Editing

Using GIS software (e.g., ArcGIS Pro), edit roadway links in `input/EMMEOutputs.gdb/TNED_HwyNet` by either updating existing link attributes or adding new links.

For the Capacity Calculator Tool to run successfully, each edited link must have complete required coding. In practice, this means valid and unique `HWYCOV0_ID`, class/speed/HOV/median coding, lane counts by period, and intersection control/turn-lane inputs. For two-way links (WAY = 0 or 2), both AB and BA direction inputs are required. If required fields or values are missing, the tool stops and reports details in the Modeller logbook.

Roadway links need unique `HWYCOV0_ID` values and complete required input coding. Check functional class, speed, HOV and median coding, period lane counts, and intersection controls and turn lanes. Reverse-direction inputs are required for two-way links (`WAY` of 0 or 2). The tool reports missing required inputs in the Modeller logbook.

The table below lists the `TNED_HwyNet` attributes required for the tool to run successfully. While editing, refer to the [ABM3 Wiki Networks](../networks.md) page for network attribute definitions.

<table>
  <thead>
    <tr>
      <th>Attribute</th>
      <th>Description</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td>HWYCOV0_ID</td>
      <td>Link ID. Must be unique.</td>
    </tr>
    <tr>
      <td>NM</td>
      <td>Roadway name</td>
    </tr>
    <tr>
      <td>AN, BN</td>
      <td>From/To node IDs. Use HNODE from <code>input/EMMEOutputs.gdb/TNED_HwyNode</code></td>
    </tr>
    <tr>
      <td>FC</td>
      <td>Functional class</td>
    </tr>
    <tr>
      <td>HOV</td>
      <td>HOV/managed lane code</td>
    </tr>
    <tr>
      <td>MED</td>
      <td>Median type</td>
    </tr>
    <tr>
      <td>WAY</td>
      <td>Directionality code</td>
    </tr>
    <tr>
      <td>SPD</td>
      <td>Coded speed</td>
    </tr>
    <tr>
      <td>ABLNEA, ABLNA, ABLNMD, ABLNP, ABLNEV</td>
      <td>AB lane counts by time period</td>
    </tr>
    <tr>
      <td>BALNEA, BALNA, BALNMD, BALNP, BALNEV</td>
      <td>BA lane counts by time period</td>
    </tr>
    <tr>
      <td>ABAU, BAAU</td>
      <td>Auxiliary lane counts</td>
    </tr>
    <tr>
      <td>ABCNT, BACNT</td>
      <td>Control type (signal/stop/etc.)</td>
    </tr>
    <tr>
      <td>ABTL, BATL</td>
      <td>Through-turn lane counts at intersection (if applicable)</td>
    </tr>
    <tr>
      <td>ABRL, BARL</td>
      <td>Right-turn lane counts at intersection (if applicable)</td>
    </tr>
    <tr>
      <td>ABLL, BALL</td>
      <td>Left-turn lane counts at intersection (if applicable)</td>
    </tr>
    <tr>
      <td>SHAPE_Length or LENGTH</td>
      <td>At least one must exist so link length can be derived. Geospatial files will typically have these already.</td>
    </tr>
  </tbody>
</table>

## Running the Tool

Once network edits are complete and saved, the tool may be ran. The tool can be ran two different ways: in stand-alone mode, or as part of an ABM3 model run.

### Stand-Alone Mode

To run in stand-alone mode:

1. Open the ABM3 scenario
2. Open Emme Modeller
3. Once in Modeller, navigate to SANDAG toolbox > Import > Run tchc
4. Populate and adjust the tool's input and settings fields directly in the tool's GUI
5. Click Run

The table below provides a description of the tool's input and settings.

<table>
  <thead>
    <tr>
      <th>Tool GUI Field</th>
      <th>Description</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td>Scenario directory</td>
      <td>Path to the ABM scenario root folder. Populated by default.</td>
    </tr>
    <tr>
      <td>Source gdb</td>
      <td>Input network geodatabase to update. If blank, the tool uses the single <code>*.gdb</code> in <code>input/</code>.</td>
    </tr>
    <tr>
      <td>Count station hourly percentage file</td>
      <td>Station hourly share file used to derive period expansion factors (typically <code>input/sta.hrpct</code>).</td>
    </tr>
    <tr>
      <td>Green-to-cycle ratio file</td>
      <td>Lookup file for signal/stop green-cycle values (typically <code>input/gc.csv</code>).</td>
    </tr>
    <tr>
      <td>Link ID list (optional)</td>
      <td>Optional text/CSV file of <code>HWYCOV0_ID</code> values to force recomputation for specific links. Recommended when you want to limit recalculation to edited links.<br><br>Use a single-column file. A header is optional and will be ignored.</td>
    </tr>
    <tr>
      <td>Managed lane capacity rate</td>
      <td>Multiplier applied to managed/HOV3+ lane capacities.</td>
    </tr>
    <tr>
      <td>Freeway capacity rate</td>
      <td>Multiplier applied to general-purpose freeway capacities.</td>
    </tr>
    <tr>
      <td>Apply extra time period capacity adjustments</td>
      <td>By default, EA, MD, and EV use the same off-peak base result. Check this box to split those into distinct 5-period capacities (EA, AM, MD, PM, EV) using built-in scaling factors. This only changes capacity fields (<code>CP*</code>, <code>CX*</code>), not travel time or delay fields.<br><br>Adjustments are ran by default.</td>
    </tr>
    <tr>
      <td>Recompute every link</td>
      <td>Recomputes all in-domain roadway links instead of only links with missing selected outputs.</td>
    </tr>
    <tr>
      <td>Treat stored zeroes as missing values</td>
      <td>Treats zero-valued outputs as missing when selecting links for recomputation.</td>
    </tr>
    <tr>
      <td>Do not write results to the geodatabase</td>
      <td>Preview mode: computes and reports results without modifying the source geodatabase. Generates a report file (directly in the root of the ABM3 scenario) with calculated values.</td>
    </tr>
  </tbody>
</table>

### As Part of an ABM3 Run

To run as part of an ABM3 model run:

1. Open the ABM3 scenario
2. Open Emme Modeller
3. Once in Modeller, navigate to SANDAG toolbox > Master run
4. Populate and adjust the tool's input and settings via `conf/sandag_abm.properties` property keys. May also leave all as default.
5. Run Model

The table below provides a description of the tool's input and settings available under `conf/sandag_abm.properties`. 

<table>
  <thead>
    <tr>
      <th>Property Key</th>
      <th>Description</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td>tchc.station.file</td>
      <td>Path to the count-station hourly percentage file (for period expansion factors), typically <code>input/sta.hrpct</code>.</td>
    </tr>
    <tr>
      <td>tchc.gc.file</td>
      <td>Path to the green-to-cycle lookup file, typically <code>input/gc.csv</code>.</td>
    </tr>
    <tr>
      <td>tchc.link.list.file</td>
      <td>Optional path to a link-ID file (HWYCOV0_ID values) used to force recomputation for specific links.</td>
    </tr>
    <tr>
      <td>tchc.managed.lane.capacity.rate</td>
      <td>Multiplier applied to managed/HOV3+ lane capacities (default: <code>1.0</code>).</td>
    </tr>
    <tr>
      <td>tchc.freeway.capacity.rate</td>
      <td>Multiplier applied to general-purpose freeway capacities (default: <code>1.0</code>).</td>
    </tr>
    <tr>
      <td>tchc.time.period.adjustments</td>
      <td>Enables optional extra period scaling for capacity outputs (CP/CX) when set to <code>true</code>.</td>
    </tr>
  </tbody>
</table>

### Stand-Alone Tool vs Full Model Run

You can run TCHC either directly from the Emme toolbox or as part of a full model run. The same calculation engine is used in both cases, but the available controls are different. The table below summarizes which settings you can configure directly and which ones are fixed or property-driven in each mode.

<table>
  <thead>
    <tr>
      <th>Setting / behavior</th>
      <th>Stand-alone Run TCHC toolbox</th>
      <th>Full model run (master_run)</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td>Whether TCHC runs</td>
      <td>You run it directly.</td>
      <td>Controlled by <code>RunModel.skipTCHC</code> (<code>true</code> = skip).</td>
    </tr>
    <tr>
      <td>Source gdb</td>
      <td>Choose in UI, or leave blank for default single-<code>*.gdb</code> lookup.</td>
      <td><code>master_run</code> requires exactly one <code>*.gdb</code> in <code>input/</code> and passes it in.</td>
    </tr>
    <tr>
      <td>Station / GC / link-list files</td>
      <td>Can be set in UI; blank uses properties fallback.</td>
      <td>Not passed by <code>master_run</code>; TCHC reads from properties.</td>
    </tr>
    <tr>
      <td>Managed/freeway capacity rates</td>
      <td>Editable in UI per run.</td>
      <td>Not passed by <code>master_run</code>; read from properties/defaults.</td>
    </tr>
    <tr>
      <td>Apply extra time period adjustments</td>
      <td>UI checkbox controls it.</td>
      <td>Not passed by <code>master_run</code>; uses <code>tchc.time.period.adjustments</code> in properties (or fallback default).</td>
    </tr>
    <tr>
      <td>Recompute every link</td>
      <td>UI checkbox available.</td>
      <td>Not exposed by <code>master_run</code>; remains default <code>false</code>.</td>
    </tr>
    <tr>
      <td>Treat zeroes as missing</td>
      <td>UI checkbox available.</td>
      <td>Not exposed by <code>master_run</code>; remains default <code>false</code>.</td>
    </tr>
    <tr>
      <td>Dry run (no write)</td>
      <td>UI checkbox available.</td>
      <td>Not exposed by <code>master_run</code>; remains default <code>false</code> (writes to gdb).</td>
    </tr>
  </tbody>
</table>

## Results, Recommended Workflow, and Troubleshooting

For network editing and QA/QC, the recommended approach is to run TCHC in stand-alone mode first, then run it in write mode after review.

1. Run **stand-alone** with **Do not write results to the geodatabase** checked.
2. Review selected-link counts and messages in the **Run TCHC report** in the Modeller logbook.
3. Review the preview CSV, `tchc_report_YYYY-MM-DD_HHMMSS.csv`, saved in the scenario root. Compare `original` and `computed` values by link ID.
4. If results look correct, clear **Do not write results to the geodatabase** and rerun with the same inputs/options to write updates to the source gdb.
5. When ready to run ABM3, run **Import network** to bring refreshed fields into Emme before assignment.

When TCHC is run as part of a full model run, it can still refresh capacities, but fewer options are exposed directly in the run flow. For controlled testing and targeted edits, stand-alone mode is usually preferred.

### Output fields written by TCHC

The calculation uses roadway class, lanes, speed, and intersection coding to update the following output groups in `TNED_HwyNet`:

<table>
  <thead>
    <tr>
      <th>Field stem</th>
      <th>Result</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td><code>CH</code></td>
      <td>Hourly roadway capacity (vehicles per hour)</td>
    </tr>
    <tr>
      <td><code>CP</code></td>
      <td>Period capacity expanded from hourly capacity</td>
    </tr>
    <tr>
      <td><code>CX</code></td>
      <td>Intersection capacity, or unconstrained sentinel where no control applies</td>
    </tr>
    <tr>
      <td><code>TM</code></td>
      <td>Free-flow link travel time (minutes)</td>
    </tr>
    <tr>
      <td><code>TX</code></td>
      <td>Intersection delay (minutes)</td>
    </tr>
  </tbody>
</table>

Fields use `AB` and `BA` prefixes and `EA`, `A`, `MD`, `P`, and `EV` suffixes. One-way links retain existing reverse-direction values. Green-to-cycle (`GC`) and per-lane capacity (`PLC`) are also updated where applicable. See the [roadway attribute definitions](../networks.md#tned-roadway-network-links-feature-class) for naming and coding conventions.

### Troubleshooting 

If the tool fails due to missing or miscoded required inputs, open the **Run TCHC report** in the Modeller logbook. The report identifies the problematic attribute(s) and lists affected `HWYCOV0_ID` values so you can locate and correct those links in `TNED_HwyNet`, then rerun the tool.

## Transit Network Considerations

The TCHC tool recalculates roadway capacity and time fields only. It does not handle anything related to transit routes that may be using existing roadway links within `TNED_HwyNet`.

You can safely edit roadway attributes on links used by transit (for example, lane, speed, control, and capacity-related fields). However, it's strongly suggested not to edit the geometry of existing roadway links in `TNED_HwyNet` (nodes, shape, and vertices) where transit is present.

Transit routes in `input/EMMEOutputs.gdb/TransitRoute` traverse `TNED_HwyNet` and depend on that roadway geometry relationship. If roadway geometry is changed, transit route linkage can be disrupted and may cause errors or warnings during **Import network**.

Recommended practice: when making roadway edits, turn on `TransitRoute` as a background reference layer and avoid reshaping roadway links that carry transit.
