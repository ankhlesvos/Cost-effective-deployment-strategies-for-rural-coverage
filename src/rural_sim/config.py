from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Literal

import numpy as np
import yaml
from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator, model_validator

# 阶段一固定场景几何：core.grid_xy / deploy_sites / run_deployment 与 runner 的导出图件
# 都按字面量 ±5 km、10 km 边长和 20 km² 中央区实现，因此只有这一组几何能被真正执行。
PHASE1_AREA_SIDE_KM = 10.0
PHASE1_CENTRAL_AREA_KM2 = 20.0


class SimulationConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    scheme: Literal["S1", "S2", "S3"] = "S1"
    placement: Literal["Grid", "Lloyd"] = "Grid"
    association_rule: Literal["nearest", "strongest"] = "nearest"
    interference_mode: Literal["noise_only", "active_only", "full_load"] = "active_only"
    propagation: Literal["karlsson", "classic"] = "karlsson"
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
    sector_peak_gain_dbi: float = 15.0
    sector_beamwidth_deg: float = Field(default=65.0, gt=0)
    sector_max_attenuation_db: float = Field(default=25.0, ge=0)
    sector_azimuths_deg: tuple[float, ...] = (0.0, 120.0, 240.0)
    receive_gain_dbi: float = 0.0
    noise_spectral_density_dbm_hz: float = -174.0
    noise_figure_db: float = Field(default=7.0, ge=0)
    shadow_std_db: float = Field(default=6.0, ge=0)

    @field_validator("area_side_km")
    @classmethod
    def lock_phase1_area_side(cls, value: float) -> float:
        # YAML 里的整数 10 已被 pydantic 规范成 float 10.0，这里只做取值锁定。
        if value != PHASE1_AREA_SIDE_KM:
            raise ValueError(
                f"阶段一仅支持 10 km × 10 km 场景：area_side_km 必须为 {PHASE1_AREA_SIDE_KM}，"
                f"收到 {value}"
            )
        return value

    @field_validator("central_area_km2")
    @classmethod
    def lock_phase1_central_area(cls, value: float) -> float:
        if value != PHASE1_CENTRAL_AREA_KM2:
            raise ValueError(
                f"阶段一仅支持中央 20 km² 场景：central_area_km2 必须为 {PHASE1_CENTRAL_AREA_KM2}，"
                f"收到 {value}"
            )
        return value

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

    @model_validator(mode="after")
    def validate_scheme(self) -> SimulationConfig:
        expected_power = {"S1": 40.0, "S2": 120.0, "S3": 40.0}[self.scheme]
        if self.transmit_power_w != expected_power:
            raise ValueError(
                f"{self.scheme} requires transmit_power_w == {expected_power} W per sector; "
                f"got {self.transmit_power_w} W"
            )
        if self.scheme == "S3" and len(self.sector_azimuths_deg) != 3:
            raise ValueError("S3 requires exactly three sector_azimuths_deg")
        return self

    @computed_field
    @property
    def sectors_per_site(self) -> int:
        """Number of independent resource sectors at every site (derived from scheme)."""
        return 3 if self.scheme == "S3" else 1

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
                 "p_min_dbm": float(cfg.p_min_dbm),
                 "sectors_per_site": cfg.sectors_per_site}
    # Keep the published S1 hash byte-for-byte compatible.  The new fields are
    # still present in the resolved JSON, but were not part of the S1 hash
    # payload; S2/S3 include them so their configurations are fully identified.
    hash_payload = resolved
    if cfg.scheme == "S1":
        stage2_fields = {
            "sectors_per_site", "sector_peak_gain_dbi", "sector_beamwidth_deg",
            "sector_max_attenuation_db", "sector_azimuths_deg",
        }
        hash_payload = {key: value for key, value in resolved.items() if key not in stage2_fields}
    # The original propagation law retains the published configuration identity.
    hash_payload = dict(hash_payload)
    if cfg.propagation == "karlsson":
        hash_payload.pop("propagation")
    if cfg.association_rule == "strongest":
        hash_payload["association_event"] = "shadowed-per-frame-v1"
    config_hash = hashlib.sha256(
        json.dumps(hash_payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return {**resolved, "config_hash": config_hash}
