# api_tools — External API Integrations

Tools for interacting with external services during evaluation. These are used by eval scripts that need data beyond what's in the cached webpages.

## Modules

### tool_arxiv.py — ArXiv Paper Lookup
`ArxivTool` wraps the `arxiv` Python library:
- `is_arxiv_pdf_link(link)`: Check if URL is an arXiv PDF
- `get_arxiv_id_from_pdf_link(link)`: Extract arXiv ID from URL
- `search_arxiv_by_id(id)`: Async search by arXiv ID
- `search_arxiv_by_title(title)`: Async search by title
- Uses `asyncio.to_thread()` for the synchronous arxiv library

### tool_googlemap.py — Google Maps Geocoding & Routing
`GoogleMapsTool` wraps the `googlemaps` Python client:
- `get_city_name(address, level)`: Geocode address to city/sublocality name
- `get_address_information(address)`: Full geocoding result
- `calculate_distance(addr1, addr2, mode)`: Driving/walking/transit distance in meters
- `calculate_travel_time(addr1, addr2, mode)`: Travel time in seconds
- Requires `GOOGLE_MAPS_API_KEY` env var

## Usage Context
Eval scripts that need Google Maps or arXiv data use these tools; the framework itself does not.
