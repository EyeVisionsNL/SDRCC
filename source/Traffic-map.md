# 2D / 3D Traffic Map

<h2 id="open-map">Open the traffic map</h2>

Open Radio View and the **2D/3D Traffic Map** where available. AIS and ADS-B observations are supplied by the enabled receivers and decoders. Map coverage depends on the station, antenna, reception and available data.

Choose 2D for a plan view or 3D for an angled view. Zoom and pan to the area of interest and use the legend to understand symbols and available layers.

<img src="screenshots/map-2d.webp" alt="2D traffic map of the Rotterdam region, with aircraft details and live layer controls." loading="lazy">

*2D traffic map of the Rotterdam region, with aircraft details and live layer controls.*

<img src="screenshots/map-3d.webp" alt="3D perspective of the same region, with the tide and wind panel and live traffic legend." loading="lazy">

*3D perspective of the same region, with the tide and wind panel and live traffic legend.*

<h2 id="marine">Vessels and marine radio</h2>

AIS vessel symbols and 3D objects help distinguish traffic types. Select a vessel for details and available credited photographs. Marine Traffic can highlight a possible speaker when a validated ATIS identity matches AIS data; a highlight is not a guaranteed identification.

Use the available marine traffic options and legend to understand the active overlays and indicators. See [Marine & ATIS](marine-and-atis.html) for radio and matching.

<img src="screenshots/map-marine.webp" alt="Close-up of the harbour, vessel labels and an available ship photograph." loading="lazy">

*Close-up of the harbour, vessel labels and an available ship photograph.*

<img src="screenshots/map-atis-match.webp" alt="Live ATIS/AIS vessel match in the 3D traffic map, with a vessel photo and the legend." loading="lazy">

*Live ATIS/AIS vessel match in the 3D traffic map, with a vessel photo and the legend.*

**AIS tracks · all vessels** shows available received AIS tracks for current vessels. Set Track length between 1 and 60 minutes (default 15); coverage depends on retained AIS-catcher history, and no positions are estimated. Configure **Own Fleet** under System → Advanced Maintenance to highlight selected vessels by MMSI with the chosen ring colour, even when stationary. Emergency Monitor ring colours are configurable for recognised emergency categories. The verified ATIS/AIS highlight is green; Auto-center on new ATIS match is optional and ATIS zoom is adjustable.

<h2 id="intelligence-zones">Maritime intelligence zones</h2>

Enable the AIS layer and **Maritime intelligence zones** in the 2D/3D map legend. The map shows local learning and optional imported OpenStreetMap context:

- **Blue points — Mapped:** imported turning points/basins, ferry terminals, berths and docks.
- **Orange areas — Learning:** operator feedback has been recorded but there are not yet sufficient similar independent examples.
- **Green areas — Learned:** at least one similar location pattern has met the three-distinct-vessel requirement.

Click a point or area for available type, name or learning/approval details. The legend shows counts, import status and a shortcut to [Maritime Intelligence settings](intelligence-maritime.html#regional-map). Pause/resume, refresh and learning reset are managed there. The layer is off by default and is shared with Remote Display when selected. The zones are advisory only, never navigation or safety boundaries.

With [Adaptive coverage](intelligence-maritime.html#adaptive-coverage) enabled, imported point features can also come from qualifying reception tiles outside the base map-point region. The zones overlay is not a display of all downloaded hazard polygons or a coverage boundary; inspect [Maritime Intelligence map status](intelligence-maritime.html#map-status) for separate structure and land/water progress.

<h2 id="aviation">Aircraft and map layers</h2>

ADS-B observations can show aircraft and helicopters with visual altitude information where available. Use the legend and layer controls to choose relevant information; optional layers depend on the station configuration. The display is for reception awareness, not certified navigation or collision avoidance.

<h2 id="share">Share the map</h2>

With Remote Display enabled, use **Share to Remote Display** to share the selected map position, zoom and layers from the operator station. See [Remote Display](bridge-view.html) for read-only display setup.
