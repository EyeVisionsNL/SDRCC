# Maritime Intelligence

[← Intelligence overview](intelligence.html)

<h2 id="maritime-learning">Teach SDRCC normal vessel behaviour</h2>

Open **Intelligence → Overview → View checks & alerts → Maritime Behaviour Awareness**. Review the vessel and its AIS replay if an alert appears. If you recognise a normal turn, circle or speed reduction, use **Normal manoeuvre** on the appropriate example. See [alert buttons](intelligence-monitoring.html#alert-actions).

Three independent similar eligible approvals can establish a pattern. Repeated feedback on the same observation does not speed up learning. This is local pattern learning, not retraining the AI model. New or different manoeuvres can still warn. Learning does not suppress independent hazard checks. [Learning rules](intelligence-reference.html#learning-rules).

<h2 id="passenger-context">Watertaxis, Waterbuses and ferries</h2>

- **Watertaxis:** recognised water taxis have their own profile. An isolated sharp turn or confirmed reported speed drop is informational on its own. Separate inconsistent-navigation or hazard evidence can still warn.
- **Waterbuses, ferries and passenger ships:** measured approaches, stable stops and slow turns with plausible movement, including near mapped berths and turning facilities can be recognised as normal passenger-service behaviour when the evidence fits.
- **Other ships:** corroborated traffic avoidance and gradual speed reductions can be informational. SDRCC considers the time between AIS reports rather than treating every large speed difference as sudden braking.

Normal observations can appear in the check details and Station Memory without raising an alert. SDRCC uses received movement and vessel profiles, not fixed routes or timetables. Identification and coverage vary. [Detailed behaviour rules](intelligence-reference.html#learning-rules).

<h2 id="hazard-awareness">Maritime Hazard Awareness</h2>

In Overview, open **View checks & alerts → Maritime Hazard Awareness**. Independent checks look for persistent circles, repeated extreme course changes, actual movement within mapped land, and possible contact with a mapped structure or another vessel. These are local CPU-based observations for operator review, not confirmed collisions or groundings. A straight line on the map crossing land alone is not evidence.

Normal manoeuvre approvals do not disable these checks. Missing or sparse AIS and incomplete geometry can cause misleading or missing observations. [Hazard evidence and limits](intelligence-reference.html#hazard-rules).

<h2 id="regional-map">Enable the regional map</h2>

In **Intelligence → Settings → Maritime Intelligence**, set a valid Home Position and enable regional map import. SDRCC downloads nearby OpenStreetMap turning facilities, ferry terminals, berths and docks; separate hazard geometry contains selected structures, land and water.

- **Pause map import:** stops use and refresh of map context, preserving caches, saved parts and learning.
- **Resume map import:** reuses usable matching caches and downloads when due.
- **Refresh map:** requests updated regional data, at most once per hour.
- **Clear learned behaviour:** permanently deletes approvals, not map data, Station Memory or active alerts. Confirm by typing `CLEAR BEHAVIOUR`; Cancel changes nothing.

Map import is optional and separate from learning. Providers receive rounded regional bounds, not vessel identities or exact AIS reports. The geometry is incomplete and is not a navigation chart.

In the [2D/3D Traffic Map](traffic-map.html#intelligence-zones), enable **Maritime intelligence zones** in the legend. Blue points are mapped features; orange areas are learning zones; green areas are learned zones. The layer does not display all hazard geometry.

<h2 id="map-status">Is the map ready?</h2>

- **Regional map import: Ready:** regional map points are ready; check the separate Structures and Land/water areas statuses.
- **Map geometry ready:** both required regional geometry groups have usable data.
- **Map data incomplete:** one or more geometry groups are missing; independent AIS checks still run.
- **Map refresh failed (cached):** the previous complete usable matching geometry remains available.
- **Land/water parts saved:** verified parts are retained and resumed automatically, even after restart. Large parts that exceed download limits are split into smaller parts; the total can increase (for example 3/4 becomes 3/7). Partial geometry is not active; a previous complete matching cache remains usable.

If the status shows a retry countdown or an error such as Invalid map provider response, leave import enabled and wait. If it persists after retries, note the provider names, errors and saved-parts count for troubleshooting. Base retry is normally one hour. Do not delete the cache, repeatedly force refresh or clear learned behaviour to solve a download error. Map provider failures are not radio or AI model faults. [Download limits and retries](intelligence-reference.html#map-download-rules).

<h2 id="adaptive-coverage">Extend the map automatically</h2>

Enable **Adaptive coverage** to gradually add up to 16 qualifying tiles where the station repeatedly receives AIS. Collection begins after enabling it. Initial regional map downloads have priority. Adaptive download progress can take many hours or days; watch the selected, cached and next-download statuses.

Disable adaptive coverage to retain the regional map and cached tiles. Pause map import to pause both base and adaptive map use. [Coverage rules](intelligence-reference.html#adaptive-rules).
