# api_tools — Services That Eval Scripts Ask

### tool_googlemap.py — Google Maps
`GoogleMapsTool`: `calculate_distance()` and `calculate_travel_time()` between two addresses (Routes API), `get_address_information()` and `get_city_name()` of an address (Geocoding API). It reads the key from `GOOGLE_MAPS_API_KEY`. Without a key, `eval_runner` does not run a script that names `GoogleMapsTool` (`needs_google_maps()`): the script would ask the judge first, for answers that cannot be scored.
- For an unknown address, or without a route, a method returns a message instead of a number or name. Scripts test the type of the result, so keep that.
- When Google cannot be asked (no or a refused key, an API that is not enabled, no quota, an outage), it raises `HarnessError`. The released scripts catch every exception of these calls and fail the check; the answer stays unscored nevertheless, since each `HarnessError` is noted (`harness.py`).
- It uses the Routes API because Google does not let new projects enable the older Directions API.
