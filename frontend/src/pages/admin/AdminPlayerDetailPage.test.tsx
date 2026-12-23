import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AdminPlayerDetailPage } from "./AdminPlayerDetailPage";

const { adminGetPlayerHistory, adminUpdateUser, adminGetRatingBreakdown } = vi.hoisted(() => ({
  adminGetPlayerHistory: vi.fn(), adminUpdateUser: vi.fn(),
  adminGetRatingBreakdown: vi.fn(),
}));

vi.mock("../../api/adminApi", () => ({
  adminGetPlayerHistory, adminUpdateUser, adminGetRatingBreakdown,
  adminDeleteUser: vi.fn(), adminGenerateInvite: vi.fn(),
}));
vi.mock("../../auth/useAuth", () => ({ useAuth: () => ({ authMode: "demo" }) }));
vi.mock("../../context/ToastContext", () => ({ useToast: () => ({ showToast: vi.fn() }) }));

describe("AdminPlayerDetailPage", () => {
  beforeEach(() => {
    adminGetPlayerHistory.mockReset().mockResolvedValue({
      user: {
        id: 1, display_name: "Sam Vale", username: null, avatar_url: null,
        calculated_skill: 3.8, seed_skill: 0, pac: 3.25, dri: null, pas_override: 4,
        primary_specialty: "DEF", secondary_specialty: null,
        is_admin: false, pocket_id_sub: null, has_pocket_id: true,
      },
      stats: { games_played: 0, season_games: 0, average_rating: 0, total_ratings: 0, skill_level: 3.8 },
      history: { items: [], total: 0 },
    });
    adminGetRatingBreakdown.mockReset().mockResolvedValue({ computed_scores: false });
    adminUpdateUser.mockReset().mockResolvedValue({ message: "updated" });
  });

  it("preserves a zero seed and sends nullable attributes without overwriting the overall rating", async () => {
    render(
      <MemoryRouter initialEntries={["/admin/players/1"]}>
        <Routes><Route path="/admin/players/:userId" element={<AdminPlayerDetailPage />} /></Routes>
      </MemoryRouter>,
    );
    const seed = await screen.findByRole("slider", { name: "Base Rating (0–5, optional)" });
    expect(seed).toHaveAttribute("aria-valuetext", "0 out of 5 stars");
    expect(screen.getByLabelText("Pace (PAC)")).toHaveValue(78);
    expect(screen.getByLabelText("Dribbling (DRI)")).toHaveAttribute("placeholder", "75 (default)");
    expect(screen.getByLabelText("Passing (PAS)")).toHaveValue(88);
    fireEvent.change(screen.getByLabelText("Passing (PAS)"), { target: { value: "" } });
    fireEvent.change(screen.getByLabelText("Shooting (SHO)"), { target: { value: "50" } });
    fireEvent.change(screen.getByLabelText("Defending (DEF)"), { target: { value: "100" } });
    const dribbling = screen.getByLabelText("Dribbling (DRI)");
    fireEvent.change(dribbling, { target: { value: "93.75" } });
    expect(dribbling).toBeInvalid();
    fireEvent.change(dribbling, { target: { value: "90" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(adminUpdateUser).toHaveBeenCalledWith(1, {
      display_name: "Sam Vale", seed_skill: 0, dri: 4.2,
      sho_override: 1, pas_override: null, def_override: 5,
      primary_specialty: "DEF", secondary_specialty: null,
    }));
  });

  it("clears a legacy zero base rating to unset", async () => {
    render(
      <MemoryRouter initialEntries={["/admin/players/1"]}>
        <Routes><Route path="/admin/players/:userId" element={<AdminPlayerDetailPage />} /></Routes>
      </MemoryRouter>,
    );
    fireEvent.click(await screen.findByRole("button", { name: "Clear Base Rating (0–5, optional)" }));
    expect(screen.getByRole("slider", { name: "Base Rating (0–5, optional)" }))
      .toHaveAttribute("aria-valuetext", "Not rated");
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(adminUpdateUser).toHaveBeenCalledWith(1, expect.objectContaining({ seed_skill: null })));
  });

  it("preserves an existing non-half-star base rating until it is edited", async () => {
    const data = await adminGetPlayerHistory();
    data.user.seed_skill = 3.3;
    render(
      <MemoryRouter initialEntries={["/admin/players/1"]}>
        <Routes><Route path="/admin/players/:userId" element={<AdminPlayerDetailPage />} /></Routes>
      </MemoryRouter>,
    );
    expect(await screen.findByRole("slider", { name: "Base Rating (0–5, optional)" }))
      .toHaveAttribute("aria-valuetext", "3.3 out of 5 stars");
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(adminUpdateUser).toHaveBeenCalledWith(1, expect.objectContaining({ seed_skill: 3.3 })));
  });

  it("explains the computed rating and labels meetup influence", async () => {
    const history = await adminGetPlayerHistory();
    history.history = {
      total: 2,
      items: [
        {
          meetup_id: 7, start_time: "2026-12-01T18:00:00Z", location: "Hall 3",
          status: "confirmed", previous_status: null, joined_at: "2026-12-01T10:00:00Z",
          score_team: null, score_individual: null, rating_avg: 4.5,
          goals: 2, assists: 1, cleansheets: 1, perf_effect: 0.05,
          weather_hero: { granted: true, used: false, tombstoned: false },
        },
        {
          meetup_id: 8, start_time: "2026-11-24T18:00:00Z", location: "Ice Rink",
          status: "waitlisted", previous_status: null, joined_at: "2026-11-24T10:00:00Z",
          score_team: null, score_individual: null, rating_avg: null,
          goals: 0, assists: 0, cleansheets: 0, perf_effect: null,
          weather_hero: { granted: false, used: false, tombstoned: false },
        },
      ],
    };
    adminGetRatingBreakdown.mockResolvedValue({
      computed_scores: true, calculated_skill: 3.9,
      baseline: { seed: 3.5, peer: 4.4, value: 3.79 },
      attributes: [{ key: "sho", score: 4.2, weight: 0.06, delta: 0.02, note: "2 goals last meetup, 5 total last 3 meetups" }],
      peer_adjustment: null, miss_streak: 2, miss_decay: -0.1,
      peer_half_life_meetups: 2, peer_share: 0.3125,
      meetup_influence: { "7": 0.3 },
    });
    render(
      <MemoryRouter initialEntries={["/admin/players/1"]}>
        <Routes><Route path="/admin/players/:userId" element={<AdminPlayerDetailPage />} /></Routes>
      </MemoryRouter>,
    );
    expect(await screen.findByText("Rating breakdown")).toBeInTheDocument();
    expect(screen.getByText("Perf")).toBeInTheDocument();
    expect(screen.getAllByText(/2G · 1A · 1C/)).toHaveLength(2);
    expect(screen.getAllByText("+0.05")).toHaveLength(2);
    expect(screen.getByText("2 goals last meetup, 5 total last 3 meetups")).toBeInTheDocument();
    expect(screen.getByText(/Peer rating/)).toBeInTheDocument();
    expect(screen.getByText(/weight 31%/)).toBeInTheDocument();
    // Peer effect on the blend: 3.79 - 3.5 seed.
    expect(screen.getByText("+0.29")).toBeInTheDocument();
    expect(screen.getByText("+0.02")).toBeInTheDocument();
    // Attributes display on the 50-100 scale: 4.2 internal -> 90.
    expect(screen.getByText("90")).toBeInTheDocument();
    expect(screen.getByText(/Miss decay/)).toBeInTheDocument();
    // Meetup 7 moved the rating and is labelled on both desktop and mobile
    // rows; meetup 8 is too old to influence it and gets no label.
    expect(screen.getAllByText("+0.3")).toHaveLength(2);
    expect(screen.getAllByTitle("Effect on current rating")).toHaveLength(2);
  });
});
