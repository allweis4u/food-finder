from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file='.env', extra='ignore')
    google_places_api_key: str = ''
    google_maps_browser_key: str = ''
    database_path: str = 'data/food_finder.sqlite3'
    default_lat: float = Field(24.1518, ge=-80, le=80)
    default_lng: float = Field(120.6638, ge=-180, le=180)
    max_requests_per_scan: int = Field(200, ge=1, le=200)
    weekly_update: bool = True
    weekly_monthly_limit: int = Field(1500, ge=0, le=4500)
    session_minutes: int = Field(60, ge=1, le=120)

    @property
    def demo(self):
        return not self.google_places_api_key.strip()
