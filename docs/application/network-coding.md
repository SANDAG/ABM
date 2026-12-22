# Network Coding

*Note: This page intended mainly for external users.*

The input ABM3 networks are edited, maintained and generated using the Transportation Network Editing Database (TNED) system, which is not accessible to external users. The networks, however, may be edited in their post-[ETL](https://pro.arcgis.com/en/pro-app/latest/help/data/data-interoperability/what-is-the-data-interoperability-extension.htm) (Extract, Transform, Load) state.

A standard network editing and modeling workflow would therefore include something like:

* Requesting the desired network(s) from SANDAG staff
* Editing the network using GIS software
* Using the [Capacity Calculator Tool](roadway-capacity.md) to calculate roadway capacities
* Running ABM3 with edited network as input

Note that this wiki does not go into details on [how to edit](https://pro.arcgis.com/en/pro-app/latest/help/editing/overview-of-desktop-editing.htm) features using GIS software and assumes the user has a foundational understanding on how to navigate GIS software. While SANDAG uses ESRI's [ArcGIS Pro](https://www.esri.com/en-us/arcgis/products/arcgis-pro/overview) software, it may be possible to use other GIS software for editing purposes.

When editing the ETL networks, it is suggested to refer to the ABM3 Wiki [Networks](../networks.md) page for descriptions and definitions of the different TNED Network components and their attributes.