# app/utils/vtu_api.py
import os

import requests

VTU_API_URL = "https://vtu.com.ng/API.php"
VTU_API_KEY = os.getenv("VTUNG_API_KEY", "")

def send_vtu_request(payload):
    payload["api_key"] = VTU_API_KEY
    try:
        res = requests.post(VTU_API_URL, data=payload, timeout=20)
        return res.json()
    except Exception as e:
        return {"status": "failed", "error": str(e)}
