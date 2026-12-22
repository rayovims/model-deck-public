"""Narrow authenticated bridge to the separate task orchestration service."""
import re
import httpx
from fastapi.responses import JSONResponse


def permitted(method, path):
    return bool(
        method == 'GET' and re.fullmatch(r'orchestration(?:/tasks/[a-f0-9]{24})?', path)
        or method == 'POST' and re.fullmatch(r'orchestration/(projects|tasks(?:/[a-f0-9]{24}/(stop|retry|guidance))?)', path)
    )


async def route(deck, method, path, data):
    if not permitted(method, path):
        return JSONResponse({'error': {'message': 'Task operation not found.'}}, status_code=404)
    base = deck.s.SETTINGS['orchestratorUrl']
    if not base:
        return JSONResponse({'error': {'message': 'No task service is configured on this server.'}}, status_code=503)
    try:
        response = await deck.s.RT.http.request(method, base + '/' + path,
            headers={'Authorization': 'Bearer ' + deck.s.API_KEY},
            json=data if method == 'POST' else None, timeout=25, follow_redirects=False)
        if response.status_code in (401, 403) or 300 <= response.status_code < 400 or len(response.content) > 4 * 1024 * 1024:
            raise ValueError('Task service response rejected.')
        return JSONResponse(response.json(), status_code=response.status_code,
                            headers={'Cache-Control': 'no-store'})
    except (httpx.HTTPError, ValueError):
        return JSONResponse({'error': {'message': 'The task service is unavailable. Restore its connection and retry.'}}, status_code=503)
