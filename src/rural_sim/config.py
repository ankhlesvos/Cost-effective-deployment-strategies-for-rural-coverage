from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Literal

import numpy as np
import yaml
from pydantic import BaseModel, ConfigDict, Field, computed_field, model_validator


class SimulationConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    scheme: Literal["S1"] = "S1"
    placement: Literal["Grid"] = "Grid"
    association_rule: Literal["nearest"] = "nearest"
    interference_mode: Literal["active_only"] = "active_only"
    population_layout: Literal["80_20", "uniform"] = "80_20"
    master_seed: int = Field(default=20261213, ge=0, lt=2**32)
    layout_seed: int | None = Field(default=None, ge=0, lt=2**32)
    population_count: int = Field(default=1000, gt=0)
    central_population_fraction: float = Field(default=0.8, gt=0, lt=1)
    area_side_km: float = Field(default=10.0, gt=0)
    central_area_km2: float = Field(default=20.0, gt=0)
    snapshot_count: int = Field(default=120, gt=0)
    max_sites: int = Field(default=100, gt=0)
    grid_spacing_m: float = Field(default=100.0, gt=0)
    activation_probability: float = Field(default=0.05, gt=0, lt=1)
    required_rate_bps: float = Field(default=30e6, gt=0)
    bandwidth_hz: float = Field(default=20e6, gt=0)
    frequency_mhz: float = Field(default=800.0, gt=0)
    base_station_height_m: float = Field(default=30.0, gt=0)
    mobile_height_m: float = Field(default=1.5, gt=0)
    transmit_power_w: float = Field(default=40.0, gt=0)
    transmit_gain_dbi: float = 8.0
    receive_gain_dbi: float = 0.0
    noise_spectral_density_dbm_hz: float = -174.0
    noise_figure_db: float = Field(default=7.0, ge=0)
    shadow_std_db: float = Field(default=6.0, ge=0)

    @model_validator(mode="after")
    def validate_geometry(self) -> SimulationConfig:
        if self.central_area_km2 >= self.area_side_km**2:
            raise ValueError("central_area_km2 must be smaller than the total area")
        grid_count = self.area_side_km * 1000 / self.grid_spacing_m
        if not grid_count.is_integer():
            raise ValueError("grid_spacing_m must evenly divide the square side")
        if self.population_layout == "80_20":
            n_central = round(self.population_count * self.central_population_fraction)
            if n_central != self.population_count * self.central_population_fraction:
                raise ValueError("central population fraction must give an integer count")
        return self

    @computed_field
    @property
    def noise_dbm(self) -> float:
        return (
            self.noise_spectral_density_dbm_hz
            + 10 * np.log10(self.bandwidth_hz)
            + self.noise_figure_db
        )

    @computed_field
    @property
    def noise_mw(self) -> float:
        return 10 ** (self.noise_dbm / 10)

    @computed_field
    @property
    def p_min_dbm(self) -> float:
        snr = np.expm1(np.log(2) * self.required_rate_bps / self.bandwidth_hz)
        return self.noise_dbm + 10 * np.log10(snr)


def load_config(path: str | Path) -> SimulationConfig:
    with Path(path).open(encoding="utf-8") as stream:
        data = yaml.safe_load(stream) or {}
    if not isinstance(data, dict):
        raise ValueError("configuration root must be a mapping")
    return SimulationConfig.model_validate(data)


def resolved_config(cfg: SimulationConfig) -> dict:
    resolved = cfg.model_dump(mode="json", round_trip=True)
    resolved |= {"noise_dbm": float(cfg.noise_dbm), "noise_mw": float(cfg.noise_mw),
                 "p_min_dbm": float(cfg.p_min_dbm)}
    config_hash = hashlib.sha256(
        json.dumps(resolved, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return {**resolved, "config_hash": config_hash}
