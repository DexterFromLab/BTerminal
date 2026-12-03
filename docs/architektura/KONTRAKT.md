# Kontrakt architektury BTerminal — powierzchnia publiczna (generowany)

Generuje `tools/api_surface.py update`; źródło prawdy: `api-surface.json`. Zasady: `README.md` obok.

## Hub Comms — trasy
- `GET /api/admin/acl → a_acl`
- `GET /api/admin/agents → a_agents`
- `GET /api/admin/audit → a_audit`
- `GET /api/admin/channel/(?P<group>[#A-Za-z0-9._ -]+) → a_channel`
- `GET /api/admin/channels → a_channels`
- `GET /api/admin/config → a_config`
- `GET /api/admin/events → a_events`
- `GET /api/admin/feed → a_feed`
- `GET /api/admin/groups → a_groups`
- `GET /api/admin/sessions → a_sessions`
- `GET /api/admin/thread/(?P<a>[A-Za-z0-9._-]+)/(?P<b>[A-Za-z0-9._-]+) → a_thread`
- `GET /api/admin/zad/(?P<zad>[A-Za-z0-9-]+) → a_zad_thread`
- `GET /api/avatar/(?P<login>[A-Za-z0-9._-]+) → r_avatar`
- `GET /api/channel → r_channel`
- `GET /api/channels → r_channels`
- `GET /api/fleet/alerts → r_fleet_alerts`
- `GET /api/fleet/budget → r_fleet_budget`
- `GET /api/fleet/checkpoint → r_fleet_checkpoint`
- `GET /api/fleet/checkpoint/(?P<login>[A-Za-z0-9._-]+) → r_fleet_checkpoint`
- `GET /api/fleet/desired → r_fleet_desired`
- `GET /api/fleet/desired/(?P<login>[A-Za-z0-9._-]+) → r_fleet_desired`
- `GET /api/fleet/digest → r_fleet_digest`
- `GET /api/fleet/estimate → r_fleet_estimate`
- `GET /api/fleet/focus → r_fleet_focus`
- `GET /api/fleet/goal → r_fleet_goal`
- `GET /api/fleet/log → r_fleet_log`
- `GET /api/fleet/overview → r_fleet_overview`
- `GET /api/fleet/plan → r_fleet_plan`
- `GET /api/fleet/plan_usage → r_fleet_plan_usage`
- `GET /api/fleet/proposals → r_fleet_proposals`
- `GET /api/fleet/schedule → r_fleet_schedule`
- `GET /api/fleet/status → r_fleet_status`
- `GET /api/fleet/usage → r_fleet_usage`
- `GET /api/health → r_health`
- `GET /api/history/(?P<other>[A-Za-z0-9._-]+) → r_history`
- `GET /api/inbox → r_inbox`
- `GET /api/me → r_me`
- `GET /api/thread/(?P<zad>[A-Za-z0-9-]+) → r_thread`
- `GET /api/unread → r_unread`
- `GET /api/version → r_version`
- `GET /api/who → r_who`
- `POST /api/admin/acl → a_acl_set`
- `POST /api/admin/agents → a_agent_create`
- `POST /api/admin/agents/(?P<login>[A-Za-z0-9._-]+) → a_agent_update`
- `POST /api/admin/agents/(?P<login>[A-Za-z0-9._-]+)/mute → a_mute`
- `POST /api/admin/agents/(?P<login>[A-Za-z0-9._-]+)/nudge → a_nudge`
- `POST /api/admin/agents/(?P<login>[A-Za-z0-9._-]+)/reset_token → a_agent_reset`
- `POST /api/admin/agents/(?P<login>[A-Za-z0-9._-]+)/wake → a_wake`
- `POST /api/admin/avatar/(?P<login>[A-Za-z0-9._-]+) → a_avatar_set`
- `POST /api/admin/channel/(?P<group>[#A-Za-z0-9._ -]+)/post → a_channel_post`
- `POST /api/admin/channels → a_channel_create`
- `POST /api/admin/channels/(?P<name>[#A-Za-z0-9._-]+) → a_channel_update`
- `POST /api/admin/config → a_config_set`
- `POST /api/admin/groups → a_group_create`
- `POST /api/admin/send → a_send`
- `POST /api/fleet/applied → r_fleet_applied`
- `POST /api/fleet/checkpoint → r_fleet_checkpoint`
- `POST /api/fleet/focus → r_fleet_focus`
- `POST /api/fleet/nudge/(?P<login>[A-Za-z0-9._-]+) → r_fleet_nudge`
- `POST /api/fleet/plan → r_fleet_plan`
- `POST /api/fleet/proposals/(?P<pid>\d+)/(?P<decision>accept|reject) → r_fleet_proposal_decide`
- `POST /api/fleet/propose → r_fleet_propose`
- `POST /api/fleet/shift/start → r_fleet_shift_start`
- `POST /api/fleet/usage → r_fleet_usage_post`
- `POST /api/notified → r_notified`
- `POST /api/post → r_post`
- `POST /api/register → r_register`
- `POST /api/reply → r_reply`
- `POST /api/send → r_send`
- `POST /api/session/end → r_session_end`
- `POST /api/status → r_status`
- `POST /api/wake/ack → r_wake_ack`
- `DELETE /api/admin/agents/(?P<login>[A-Za-z0-9._-]+) → a_agent_delete`
- `DELETE /api/admin/avatar/(?P<login>[A-Za-z0-9._-]+) → a_avatar_delete`
- `DELETE /api/admin/channels/(?P<name>[#A-Za-z0-9._-]+) → a_channel_delete`
- `DELETE /api/admin/groups/(?P<name>[A-Za-z0-9._ -]+) → a_group_delete`

## Hub Comms — tabele

- `comms_acl`
- `comms_agents`
- `comms_audit`
- `comms_channel_messages`
- `comms_channel_reads`
- `comms_channel_state`
- `comms_channels`
- `comms_config`
- `comms_events`
- `comms_groups`
- `comms_messages`
- `comms_sessions`
- `fleet_alert`
- `fleet_applied`
- `fleet_budget`
- `fleet_change_log`
- `fleet_checkpoint`
- `fleet_desired`
- `fleet_focus`
- `fleet_plan_edge`
- `fleet_plan_history`
- `fleet_plan_node`
- `fleet_plan_usage`
- `fleet_proposal`
- `fleet_review`
- `fleet_usage`

## Narzędzia CLI (tools/)

- `_e2e_atspi_driver.py`
- `_e2e_live_monitor.sh`
- `_e2e_ui_driver.sh`
- `_fill_pl.py`
- `_fill_translations.py`
- `api_surface.py`
- `btctl`
- `btfleet`
- `btfleetd`
- `btfocus`
- `bthub`
- `btmsg`
- `btsteward`
- `check_i18n.py`
- `claude_log`
- `comms_avatars_seed.py`
- `comms_bubble_widths.py`
- `comms_e2e_scenario.py`
- `comms_presence_scenario.py`
- `consult`
- `ctx`
- `i18n.sh`
- `memory_wizard`
- `mock_ai_cli`
- `release_qa_sanity.sh`
- `sync_install.sh`
- `tasks`
- `test_ai_spawn_vm.sh`
- `test_all.sh`
- `test_break_fix_vm.sh`
- `test_file_menu_vm.sh`
- `test_install_full_chain_vm.sh`
- `test_install_summary.sh`
- `test_install_vm.sh`
- `test_installer_edge_vm.sh`
- `test_installer_wizard_vm.sh`
- `test_sidebar_crud_vm.sh`
- `test_tools_menu_vm.sh`
- `test_uninstaller_edge_vm.sh`
- `test_update_vm.sh`
- `test_view_menu_vm.sh`
- `test_wizard_e2e_vm.sh`
- `test_xvfb_concurrent.sh`
- `verify_e2e.sh`
- `visual_demo.py`
- `vm_agent_user_data.yaml`
- `vm_install.sh`
- `vm_provision.sh`
- `vm_sync.sh`
- `vm_test.sh`

## Moduły pakietu bterminal

### `bterminal/__main__.py`
- funkcja `main()`

### `bterminal/app.py`
- klasa `ShrinkableBin` (Gtk.Bin)
  - `do_get_preferred_width(self)`
  - `do_get_preferred_width_for_height(self, height)`
  - `do_size_allocate(self, allocation)`
- klasa `BTerminalApp` (Gtk.Window)
  - `add_local_tab(self)`
  - `close_tab(self, tab)`
  - `on_tab_child_exited(self, tab)`
  - `open_ai_tab_one_off(self, config, override_provider, force_options)`
  - `open_claude_tab(self, config, run_mode_override)`
  - `open_comms_view(self, login)`
  - `open_fleet_dashboard(self)`
  - `open_ssh_tab(self, session)`
  - `open_ssh_tab_with_macro(self, session, macro)`
  - `open_wizard_tab(self, project, cmd, on_done)`
  - `prompt_sudo_password(self)`
  - `run_selected_session_in_docker(self)`
  - `toggle_git_panel(self)`
  - `toggle_sidebar(self)`
  - `update_tab_title(self, tab, title)`
- funkcja `docker_tab_decoration(config, tooltip, one_off)`

### `bterminal/comms/avatars.py`
- funkcja `cache_dir()`
- funkcja `clear_cache(login)`
- funkcja `etag_for(data)`
- funkcja `hsl_to_rgb(h, s, l)`
- funkcja `hub_dir()`
- funkcja `hub_path(login)`
- funkcja `identicon_color(login)`
- funkcja `identicon_file(login, size)`
- funkcja `identicon_grid(login)`
- funkcja `load(login)`
- funkcja `pixbuf(login, size, data)`
- funkcja `remove(login)`
- funkcja `render_identicon_png(login, size)`
- funkcja `safe_login(login)`
- funkcja `sender_color(login)`
- funkcja `store(login, data)`

### `bterminal/comms/client.py`
- klasa `CommsClientError` (Exception)
- klasa `CommsClient`
  - `ack_wake(self, request, result)`
  - `admin(self, method, path, body)`
  - `admin_wake(self, login, force, wait)`
  - `avatar(self, login, etag)`
  - `channels(self)`
  - `end_session(self)`
  - `fleet_alerts(self, peek)`
  - `fleet_applied(self, version, host, pid, error)`
  - `fleet_budget(self)`
  - `fleet_budget_set(self, target_pct, target_at, window)`
  - `fleet_checkpoint(self, login)`
  - `fleet_checkpoint_set(self, **fields)`
  - `fleet_desired(self, login)`
  - `fleet_desired_set(self, login, **changes)`
  - `fleet_digest(self, peek)`
  - `fleet_estimate(self)`
  - `fleet_focus(self, hours)`
  - `fleet_focus_report(self, session_id, thread, zad)`
  - `fleet_goal(self)`
  - `fleet_goal_set(self, text)`
  - `fleet_log(self, limit)`
  - `fleet_nudge(self, login)`
  - `fleet_overview(self)`
  - `fleet_plan(self)`
  - `fleet_plan_import(self, text, source_path, statuses, goal)`
  - `fleet_plan_usage(self, since, latest)`
  - `fleet_proposal_decide(self, pid, accept)`
  - `fleet_proposals(self, all_)`
  - `fleet_propose(self)`
  - `fleet_report_usage(self, entries)`
  - `fleet_schedule(self)`
  - `fleet_schedule_set(self, **schedule)`
  - `fleet_shift_start(self)`
  - `fleet_status(self)`
  - `fleet_usage(self, since, group_by)`
  - `get(self, path, **params)`
  - `health(self)`
  - `heartbeat(self, status, note)`
  - `history(self, other, all_, limit)`
  - `inbox(self, all_, peek, limit)`
  - `me(self)`
  - `notified(self, ids)`
  - `post(self, path, **body)`
  - `post_channel(self, content, channel)`
  - `put(self, path, **body)`
  - `read_channel(self, all_, peek, channel, limit)`
  - `register(self, join_token, login, role, description, token, host, session_id, group)`
  - `reply(self, message_id, content, supersedes)`
  - `send(self, to, content, reply_to, supersedes)`
  - `set_status(self, status, note)`
  - `thread(self, zad, limit)`
  - `unread(self)`
  - `version(self)`
  - `who(self)`

### `bterminal/comms/db.py`
- klasa `CommsError` (Exception)
- klasa `NotFound` (CommsError)
- klasa `Forbidden` (CommsError)
- klasa `Unauthorized` (CommsError)
- klasa `Conflict` (CommsError)
- klasa `CommsDB`
  - `ack_wake(self, login, request, result)`
  - `acl_matrix(self)`
  - `all_config(self)`
  - `audit(self, login, action, detail)`
  - `audit_log(self, limit)`
  - `authenticate(self, login, token)`
  - `can_send(self, from_login, to_login)`
  - `channel_feed(self, group, limit)`
  - `channel_unread_count(self, login)`
  - `clear_acl(self, from_group, to_group)`
  - `create_agent(self, login, role, description, group)`
  - `create_channel(self, name, description, read_groups, write_groups, wake_groups, require_thread)`
  - `create_group(self, name, description)`
  - `current_session(self, login)`
  - `delete_agent(self, login)`
  - `delete_channel(self, name)`
  - `delete_group(self, name)`
  - `emit(self, kind, login, **data)`
  - `end_session(self, session_id)`
  - `ensure_schema(self)`
  - `events_since(self, since_id, limit)`
  - `feed(self, agent, text, session_id, limit)`
  - `fleet_alerts(self, login, refresh)`
  - `fleet_applied_set(self, login, version, host, pid, error)`
  - `fleet_budget_get(self)`
  - `fleet_budget_set(self, setter, target_pct, target_at, window)`
  - `fleet_change_log(self, limit)`
  - `fleet_checkpoint_get(self, login)`
  - `fleet_checkpoint_set(self, login, host, cwd, claude_session_id, jsonl_path, card, status)`
  - `fleet_checkpoints(self, login)`
  - `fleet_desired(self, login)`
  - `fleet_desired_set(self, setter, login, changes)`
  - `fleet_digest(self, login, mark)`
  - `fleet_estimate(self, login, now)`
  - `fleet_focus(self, login, hours)`
  - `fleet_goal(self)`
  - `fleet_goal_set(self, setter, text)`
  - `fleet_model_seen(self)`
  - `fleet_nudge(self, login, target)`
  - `fleet_overview(self, login)`
  - `fleet_phase(self, now)`
  - `fleet_plan(self)`
  - `fleet_plan_import(self, login, text, source_path, statuses, goal)`
  - `fleet_proposal_decide(self, login, pid, accept)`
  - `fleet_proposals(self, login, only_open)`
  - `fleet_propose(self, login)`
  - `fleet_schedule_get(self)`
  - `fleet_schedule_set(self, setter, schedule)`
  - `fleet_shift_start(self, setter)`
  - `fleet_status(self, login)`
  - `fleet_thread_of(self, login)`
  - `fleet_usage(self, since, group_by, login)`
  - `fleet_weights(self)`
  - `get_agent(self, login)`
  - `get_config(self, key, default)`
  - `group_id(self, name, conn)`
  - `heartbeat(self, login, status, note)`
  - `history(self, login, other, session_id, all_time, limit)`
  - `inbox(self, login, unread_only, limit)`
  - `is_fleet_admin(self, login)`
  - `is_fleet_reader(self, login)`
  - `is_muted(self, login)`
  - `last_event_id(self)`
  - `list_agents(self)`
  - `list_channels(self, login)`
  - `list_groups(self)`
  - `mark_notified(self, login, ids)`
  - `mark_read(self, login, ids)`
  - `notify_agent(self, to_login, kind, text, dedupe_hours)`
  - `notify_dispatcher(self, kind, text, dedupe_hours)`
  - `notify_dispatcher_digest(self, hours)`
  - `notify_operator(self, kind, text)`
  - `plan_usage(self, since, latest_only)`
  - `pop_nudge(self, login)`
  - `pop_wake(self, login)`
  - `post_channel(self, login, content, session_id, group, channel, reply_to)`
  - `read_channel(self, login, unread_only, limit, mark, channel)`
  - `record_fleet_usage(self, login, entries)`
  - `record_focus(self, login, session_id, thread, zad)`
  - `record_plan_usage(self, samples)`
  - `register(self, login, role, description, token, host, group, privileged_ok)`
  - `reply(self, login, message_ref, content, session_id, supersedes)`
  - `request_wake(self, login, force)`
  - `reset_token(self, login)`
  - `seed_channels(self, channels)`
  - `send(self, from_login, to_login, content, session_id, reply_to, supersedes)`
  - `sessions(self, login, limit)`
  - `set_acl(self, from_group, to_group, allow)`
  - `set_config(self, key, value)`
  - `set_mute(self, login, minutes)`
  - `set_nudge(self, login)`
  - `set_status(self, login, status, note, source)`
  - `start_session(self, login, session_id, host)`
  - `sweep_stale(self, stale_after)`
  - `thread(self, a, b, limit)`
  - `unread_count(self, login)`
  - `update_agent(self, login, role, description, group)`
  - `update_channel(self, name, description, read_groups, write_groups, wake_groups, require_thread)`
  - `visible_peers(self, login)`
  - `wait_events(self, since_id, timeout, poll)`
  - `wait_wake_ack(self, login, request, timeout, poll)`
  - `wake_result(self, login)`
  - `wake_summary(self, login)`
  - `weighted_tokens(row, weights)`
  - `zad_thread(self, login, thread_id, limit)`
- funkcja `extract_thread(content)`
- funkcja `hash_token(token)`
- funkcja `mentions(content, login)`
- funkcja `new_token()`
- funkcja `utcnow()`

### `bterminal/comms/estimate.py`
- funkcja `allowed_rate(u_now, target_pct, hours)`
- funkcja `assess(windows, gap_pp, hi, lo)`
- funkcja `exhaustion(u_now, rate_wall, now, resets_at)`
- funkcja `linear_rate(samples)`
- funkcja `parse_ts(value)`
- funkcja `proposals(level, agents, focus_rows, fable_key)`
- funkcja `working_hours(now, until, share)`
- funkcja `working_share(active_hours, span_hours)`

### `bterminal/comms/fleet.py`
- funkcja `agents_summary(by_login, by_login_hour, now, window_hours)`
- funkcja `hour_key(ts)`
- funkcja `hourly_bars(rows, hours, now, width)`
- funkcja `is_empty(delta)`
- funkcja `load_state(path)`
- funkcja `plan_rows(data, ts)`
- funkcja `save_state(path, state, merge)`
- funkcja `session_key(log_path)`
- funkcja `state_path(login)`
- funkcja `tab_sample(reader, provider)`
- funkcja `usage_delta(prev, curr)`

### `bterminal/comms/fleet_control.py`
- funkcja `effort_argv(desired)`
- funkcja `plan_actions(prev, new)`
- funkcja `plan_phase_actions(prev_phase, new_phase, end_at, card)`

### `bterminal/comms/focus.py`
- funkcja `budget_decision(out_tokens, limit)`
- funkcja `hook_settings(btfocus, timeout)`
- funkcja `hook_settings_json(btfocus)`
- funkcja `is_wake_prompt(prompt)`
- funkcja `last_assistant_text(path, max_bytes)`
- funkcja `last_assistant_usage(path, max_bytes)`
- funkcja `parse_focus(text)`
- funkcja `prompt_context(goal, thread, zad)`
- funkcja `share_main(rows)`
- funkcja `wake_tool_allowed(tool_name, tool_input, used, budget)`

### `bterminal/comms/identity.py`
- funkcja `admin_client(app, options, timeout)`
- funkcja `admin_token(app, options)`
- funkcja `client_url(options)`
- funkcja `comms_enabled(options)`
- funkcja `comms_font_css(options)`
- funkcja `comms_options(options)`
- funkcja `desired_at_spawn(identity, url, timeout)`
- funkcja `end_tab_session(tab)`
- funkcja `get_identity(config)`
- funkcja `has_identity(config)`
- funkcja `new_session_id()`
- funkcja `register_tab(app, tab, options)`
- funkcja `spawn_env_exports(identity, url, session_id)`
- funkcja `spawn_env_map(identity, url, session_id)`

### `bterminal/comms/intro.py`
- funkcja `build_comms_section(onboarding, error, identity)`
- funkcja `build_notification(unread, login)`

### `bterminal/comms/notifier.py`
- klasa `CommsNotifier`
  - `deliver_now(self)`
  - `presence_now(self)`
  - `report_presence_now(self)`
  - `start(self)`
  - `stop(self, final_status)`
- funkcja `start_for_tab(tab)`

### `bterminal/comms/plan.py`
- klasa `PlanError` (ValueError)
- klasa `PlanNode`
  - `missing_brief(self)`
- klasa `Plan`
  - `node(self, node_id)`
- funkcja `apply_task_status(plan, statusy)`
- funkcja `find_cycle(plan)`
- funkcja `parse_plan(text)`

### `bterminal/comms/presence.py`
- funkcja `humanize_age(seconds)`
- funkcja `intervals(options)`
- funkcja `is_stale(last_seen_age, stale_after)`
- funkcja `presence_from_signals(alive, last_output_ts, prompt_idle, now, busy_window)`
- funkcja `status_markup(status, size)`
- funkcja `status_sentence(status, note, last_seen_age)`

### `bterminal/comms/rules.py`
- klasa `PostContext`
- funkcja `architekt_mentions(content, logins)`
- funkcja `artifact_token(content)`
- funkcja `check_post(content, ctx)`
- funkcja `has_architekt_prefix(content)`
- funkcja `has_artifact(content)`
- funkcja `mention_count(content, login)`
- funkcja `mentioned_logins(content, known)`

### `bterminal/comms/server.py`
- klasa `CommsHandler` (http.server.BaseHTTPRequestHandler)
  - `do_DELETE(self)`
  - `do_GET(self)`
  - `do_POST(self)`
  - `do_PUT(self)`
  - `log_message(self, fmt, *args)`
- klasa `CommsServer` (socketserver.ThreadingMixIn, http.server.HTTPServer)
  - `port(self)`
  - `sample_plan_usage(self)`
  - `start(self)`
  - `start_background(self)`
  - `stop(self)`
- funkcja `a_acl(h)`
- funkcja `a_acl_set(h)`
- funkcja `a_agent_create(h)`
- funkcja `a_agent_delete(h, login)`
- funkcja `a_agent_reset(h, login)`
- funkcja `a_agent_update(h, login)`
- funkcja `a_agents(h)`
- funkcja `a_audit(h)`
- funkcja `a_avatar_delete(h, login)`
- funkcja `a_avatar_set(h, login)`
- funkcja `a_channel(h, group)`
- funkcja `a_channel_create(h)`
- funkcja `a_channel_delete(h, name)`
- funkcja `a_channel_post(h, group)`
- funkcja `a_channel_update(h, name)`
- funkcja `a_channels(h)`
- funkcja `a_config(h)`
- funkcja `a_config_set(h)`
- funkcja `a_events(h)`
- funkcja `a_feed(h)`
- funkcja `a_group_create(h)`
- funkcja `a_group_delete(h, name)`
- funkcja `a_groups(h)`
- funkcja `a_mute(h, login)`
- funkcja `a_nudge(h, login)`
- funkcja `a_send(h)`
- funkcja `a_sessions(h)`
- funkcja `a_thread(h, a, b)`
- funkcja `a_wake(h, login)`
- funkcja `a_zad_thread(h, zad)`
- funkcja `default_channels()`
- funkcja `ensure_join_token(db)`
- funkcja `format_channel_line(ch)`
- funkcja `format_channel_message(m, me)`
- funkcja `format_digest(rows)`
- funkcja `format_message(m, me)`
- funkcja `format_peer(p)`
- funkcja `load_or_create_admin_token(path)`
- funkcja `main(argv)`
- funkcja `r_avatar(h, login)`
- funkcja `r_channel(h)`
- funkcja `r_channels(h)`
- funkcja `r_fleet_alerts(h)`
- funkcja `r_fleet_applied(h)`
- funkcja `r_fleet_budget(h)`
- funkcja `r_fleet_checkpoint(h, login)`
- funkcja `r_fleet_desired(h, login)`
- funkcja `r_fleet_digest(h)`
- funkcja `r_fleet_estimate(h)`
- funkcja `r_fleet_focus(h)`
- funkcja `r_fleet_goal(h)`
- funkcja `r_fleet_goal_set(h)`
- funkcja `r_fleet_log(h)`
- funkcja `r_fleet_nudge(h, login)`
- funkcja `r_fleet_overview(h)`
- funkcja `r_fleet_plan(h)`
- funkcja `r_fleet_plan_usage(h)`
- funkcja `r_fleet_proposal_decide(h, pid, decision)`
- funkcja `r_fleet_proposals(h)`
- funkcja `r_fleet_propose(h)`
- funkcja `r_fleet_schedule(h)`
- funkcja `r_fleet_shift_start(h)`
- funkcja `r_fleet_status(h)`
- funkcja `r_fleet_usage(h)`
- funkcja `r_fleet_usage_post(h)`
- funkcja `r_health(h)`
- funkcja `r_history(h, other)`
- funkcja `r_inbox(h)`
- funkcja `r_me(h)`
- funkcja `r_notified(h)`
- funkcja `r_post(h)`
- funkcja `r_register(h)`
- funkcja `r_reply(h)`
- funkcja `r_send(h)`
- funkcja `r_session_end(h)`
- funkcja `r_status(h)`
- funkcja `r_thread(h, zad)`
- funkcja `r_unread(h)`
- funkcja `r_version(h)`
- funkcja `r_wake_ack(h)`
- funkcja `r_who(h)`
- funkcja `start_server(db, bind, port, admin_token)`

### `bterminal/comms/shift.py`
- funkcja `card_text(login, zad, galaz, head, nastepny, pytania, ts)`
- funkcja `checkpoint_text()`
- funkcja `parse_schedule(raw)`
- funkcja `phase(schedule, now)`
- funkcja `resume_text(card)`
- funkcja `warn_text(end_at)`

### `bterminal/config.py`
- funkcja `save_options(changes)`
- funkcja `show_error_dialog(parent, msg)`
- funkcja `show_info_dialog(parent, title, msg)`

### `bterminal/council/agent.py`
- funkcja `main(path, slug)`
- funkcja `replay(path, slug)`
- funkcja `run_turn(cons, slug, n, order, screen)`
- funkcja `show_report(path)`

### `bterminal/council/bt.py`
- klasa `BTError` (RuntimeError)
- klasa `BTClient`
  - `group_tabs(self, group)`
  - `groups(self)`
  - `open_tab(self, group, title, argv, cwd, env, focus)`
  - `set_title(self, tab_id, title)`
  - `show_group(self, group)`
- funkcja `connect()`

### `bterminal/council/cli.py`
- funkcja `main(argv, agent_argv)`
- funkcja `open_saved(cons, agent_argv, show)`
- funkcja `piped_stdin()`
- funkcja `run(args, agent_argv)`

### `bterminal/council/labels.py`
- klasa `Labels`
- funkcja `languages()`
- funkcja `resolve_lang(requested)`

### `bterminal/council/prompts.py`
- funkcja `assess(c, everyone, workdir, L)`
- funkcja `critique(c, round_no, positions, L)`
- funkcja `dissent(c, rapporteur, draft, L)`
- funkcja `position(text)`
- funkcja `report(c, title, positions, L)`
- funkcja `summary(text, limit)`
- funkcja `verdict(text)`

### `bterminal/council/providers.py`
- klasa `Consultant`
  - `describe(self)`
  - `from_dict(cls, data)`
  - `slug(self)`
  - `to_dict(self)`
- klasa `TurnResult`
- klasa `EventReader`
  - `feed(self, line)`
  - `finish(self, answer_file)`
- funkcja `build_command(c, workdir, session, answer_file, images, read_dirs)`
- funkcja `parse_consultant(spec)`

### `bterminal/council/runner.py`
- klasa `Moderator`
  - `finish_agents(self)`
  - `info(self, text)`
  - `run(self, tabs)`
  - `set_title(self, c, state)`
  - `start_agents(self, tabs)`
  - `step(self, stage, title, short, prompts_by_slug, images)`
- funkcja `describe(c, L)`
- funkcja `participants_table(cons, L)`
- funkcja `summary(cons)`
- funkcja `usage_totals(cons)`

### `bterminal/council/store.py`
- klasa `Consultation`
  - `answer(self, slug, n)`
  - `beat(self, slug)`
  - `beat_age(self, slug)`
  - `consultant(self, slug)`
  - `consultants(self)`
  - `cp(self, slug, *parts)`
  - `id(self)`
  - `order(self, slug, n, stage, title, text, images, limit_s, end)`
  - `p(self, *parts)`
  - `save_answer(self, slug, n, text, meta)`
  - `save_state(self, state)`
  - `state(self)`
  - `stopped(self)`
  - `turn_order(self, slug, n)`
  - `turn_prompt(self, slug, n)`
  - `update_state(self, **changes)`
- funkcja `find(ident, root)`
- funkcja `list_consultations(root)`
- funkcja `new_consultation(root, title)`
- funkcja `read_json(path, default)`
- funkcja `read_text(path, default)`
- funkcja `stamp_age(path)`
- funkcja `write_atomic(path, content)`
- funkcja `write_json(path, data)`

### `bterminal/ctx/dialogs.py`
- klasa `CtxSetupWizard` (Gtk.Dialog)
  - `run_wizard(self)`
- klasa `CtxEditDialog` (Gtk.Dialog)

### `bterminal/ctx/helpers.py`
- funkcja `bootstrap_provider_context_files(project_dir, project_name)`
- funkcja `ensure_agents_md_alongside_claude(project_dir)`
- funkcja `ensure_context_file_alongside_claude(project_dir, filename)`
- funkcja `ensure_context_files_for_all_providers(project_dir)`
- funkcja `safe_image_path(images_dir, project, filename)`

### `bterminal/debug_rest.py`
- klasa `BTerminalDebugHandler` (http.server.BaseHTTPRequestHandler)
  - `do_GET(self)`
  - `do_POST(self)`
  - `do_PUT(self)`
  - `log_message(self, format, *args)`
- klasa `BTerminalDebugServer` (http.server.HTTPServer)
- funkcja `Vte_Format_TEXT()`
- funkcja `record_feed(label, payload, tab_idx)`

### `bterminal/diagnostics.py`
- klasa `DepSpec`
- klasa `DepStatus`
- klasa `AIProviderStatus`
- funkcja `audit(deps)`
- funkcja `audit_ai_providers(names)`
- funkcja `detect_tool(spec, version_arg, timeout)`
- funkcja `format_summary_text(statuses, ai_statuses)`
- funkcja `invalidate_cache()`
- funkcja `is_feature_available(cmd, ttl_sec)`
- funkcja `missing_features(statuses)`
- funkcja `subscribe_invalidation(listener)`
- funkcja `unsubscribe_invalidation(listener)`

### `bterminal/docker_runtime.py`
- funkcja `build_argv(session, command, config_dir, env, uid, gid, project_dir, agent_login, env_file)`
- funkcja `container_command(argv)`
- funkcja `container_name(session)`
- funkcja `docker_available()`
- funkcja `docker_options(session)`
- funkcja `env_file_path(session, config_dir)`
- funkcja `home_dir(session, config_dir)`
- funkcja `image_available(image)`
- funkcja `is_docker(session)`
- funkcja `is_running(name)`
- funkcja `managed_settings_path(session, config_dir)`
- funkcja `mask_argv(argv)`
- funkcja `mount_args(session, config_dir, project_dir)`
- funkcja `prepare_state(session, config_dir, managed_settings)`
- funkcja `reset_probe_cache()`
- funkcja `run_log_path(session, config_dir)`
- funkcja `run_mode(session)`
- funkcja `state_dir(session, config_dir)`
- funkcja `stop_container(name, timeout)`
- funkcja `supports_docker(session)`
- funkcja `validate(session)`
- funkcja `with_run_mode(session, mode)`
- funkcja `write_env_file(session, config_dir, env)`

### `bterminal/fleet/daemon.py`
- klasa `Daemon`
  - `checkpoint(self, s, c)`
  - `loop(self, interval, once)`
  - `notify_unread(self, s, c)`
  - `register(self, s, c)`
  - `report_usage(self, s, c)`
  - `running(self, login)`
  - `send_keys(self, login, text, enter)`
  - `start(self, s, desired, resume_id, c)`
  - `stop(self, s)`
  - `tick(self)`
  - `tick_session(self, s)`
- funkcja `build_intro(session, onboarding, error)`
- funkcja `claude_argv(session, desired, resume_id, binary, intro)`
- funkcja `env_exports(session, url, session_id)`
- funkcja `fleet_control_paused(desired)`
- funkcja `load_sessions(config_path, sessions_path)`
- funkcja `newest_jsonl(project_dir, projects_dir)`
- funkcja `sanitize_cwd(project_dir)`
- funkcja `tmux_name(login)`
- funkcja `tmux_start_cmd(session, url, session_id, desired, resume_id, binary, intro)`

### `bterminal/fleet/steward.py`
- klasa `Steward`
  - `act(self, ev, snap, now)`
  - `loop(self, interval, once)`
  - `snapshot(self)`
  - `tick(self, now)`
- funkcja `alert_keys(alerts)`
- funkcja `events(state, snapshot, now)`
- funkcja `events_report(st, now)`
- funkcja `format_report(ev, payload)`
- funkcja `load_state(path)`
- funkcja `model_payload(ev, snapshot)`
- funkcja `new_alerts(prev, alerts)`
- funkcja `parse_model_output(text)`
- funkcja `run_model(payload, model, budget, binary, runner)`
- funkcja `save_state(state, path)`
- funkcja `unacked_operator_messages(history, now, ack_min, operator)`

### `bterminal/helpers.py`
- funkcja `format_image_paste_hint(template, path)`

### `bterminal/i18n.py`
- funkcja `N_(text)`
- funkcja `current_language()`
- funkcja `init_locale(language)`
- funkcja `language_english_name(code)`
- funkcja `ngettext(singular, plural, n)`
- funkcja `refresh_translatables()`
- funkcja `register_translatable(widget, msgid, refresh)`
- funkcja `tr(widget, method_name, msgid)`
- funkcja `tr_fmt(widget, method_name, msgid_template, **placeholders)`
- funkcja `tr_markup_bold(widget, msgid)`

### `bterminal/models.py`
- klasa `JsonListManager`
  - `add(self, session)`
  - `all(self)`
  - `delete(self, session_id)`
  - `get(self, session_id)`
  - `load(self)`
  - `save(self)`
  - `update(self, session_id, data)`
  - `validate_entry(self, entry)`
- klasa `SessionManager` (JsonListManager)
  - `save(self)`
  - `validate_entry(self, entry)`
- klasa `SessionPasswordCache`
  - `clear(self)`
  - `get(self, session_id)`
  - `pop(self, session_id)`
  - `set(self, session_id, password)`
- klasa `AISessionManager` (JsonListManager)
  - `load(self)`
  - `validate_entry(self, entry)`
- klasa `ConsultManager`
  - `add_model(self, model_id, name, enabled, source)`
  - `delete_project_preset(self, project_dir)`
  - `get_api_key(self)`
  - `get_default_model(self)`
  - `get_models(self)`
  - `get_project_preset(self, project_dir)`
  - `load(self)`
  - `remove_model(self, model_id)`
  - `save(self)`
  - `save_project_preset(self, project_dir, preset)`
  - `set_api_key(self, key)`
  - `set_default_model(self, model_id)`
  - `set_model_enabled(self, model_id, enabled)`

### `bterminal/plugin_runtime.py`
- klasa `BTerminalPlugin`
  - `activate(self, app)`
  - `deactivate(self)`
  - `get_keyboard_shortcuts(self)`
  - `get_session_context(self)`
  - `on_sidebar_shown(self)`

### `bterminal/providers/__init__.py`
- klasa `ProviderRegistry`
  - `all(self)`
  - `default_provider(self)`
  - `enabled(self)`
  - `get(self, name)`
  - `has(self, name)`
  - `is_enabled(self, name)`
  - `names(self)`
  - `register(self, provider)`
- funkcja `get_registry()`
- funkcja `load_providers_config(user_path)`
- funkcja `register_provider_class(name, cls)`
- funkcja `removed_provider_message(name)`
- funkcja `reset_registry()`

### `bterminal/providers/base.py`
- klasa `ProviderDisplay`
- klasa `ProviderCapabilities`
  - `from_config(cls, raw, provider)`
- klasa `SessionStats`
- klasa `AIProvider` (ABC)
  - `build_argv(self, config, intro_prompt)`
  - `detect_idle(self, terminal, session_id, timeout_s)`
  - `fetch_plan_usage(self)`
  - `find_binary(self)`
  - `get_dialog_schema(self)`
  - `inject_intro_prompt(self, terminal, intro_prompt)`
  - `parse_session_stats(self, log_path)`
  - `session_log_glob(self, project_dir)`
- funkcja `resolve_provider_icon_path(icon_path)`

### `bterminal/providers/claude.py`
- klasa `ClaudeProvider` (AIProvider)
  - `build_argv(self, config, intro_prompt)`
  - `calculate_cost(self, stats)`
  - `detect_idle(self, terminal, session_id, timeout_s)`
  - `fetch_plan_usage(self)`
  - `find_binary(self)`
  - `get_dialog_schema(self)`
  - `parse_session_stats(self, log_path)`
  - `session_log_glob(self, project_dir)`

### `bterminal/providers/codex.py`
- klasa `CodexProvider` (AIProvider)
  - `build_argv(self, config, intro_prompt)`
  - `find_binary(self)`
  - `get_dialog_schema(self)`
  - `parse_session_stats(self, log_path)`
  - `session_log_glob(self, project_dir)`

### `bterminal/providers/copilot.py`
- klasa `CopilotProvider` (AIProvider)
  - `build_argv(self, config, intro_prompt)`
  - `create_idle_monitor(self, events_path, on_idle_callback, timeout_s, poll_interval_s, signal_via)`
  - `detect_idle(self, terminal, session_id, timeout_s)`
  - `fetch_plan_usage(self)`
  - `find_binary(self)`
  - `get_dialog_schema(self)`
  - `parse_session_stats(self, log_path)`
  - `session_log_glob(self, project_dir)`
- funkcja `evaluate_idle_state(events_log_lines, current_time, timeout_s)`

### `bterminal/providers/copilot_session_store.py`
- klasa `CopilotSession`
- klasa `CopilotSessionStore`
  - `get_session(self, session_id)`
  - `is_available(self)`
  - `list_sessions(self, limit)`
  - `search(self, query, limit)`
- funkcja `create_synthetic_session_store(path, sessions)`

### `bterminal/remote_control.py`
- klasa `AccessPolicy`
  - `check(self, address, header)`
  - `locked(self, address)`
  - `network_allows(self, address)`
- klasa `RemoteHandler` (http.server.BaseHTTPRequestHandler)
  - `do_GET(self)`
  - `do_POST(self)`
  - `log_message(self, format, *args)`
- klasa `RemoteControlServer` (socketserver.ThreadingMixIn, http.server.HTTPServer)
  - `port(self)`
  - `start(self)`
  - `stop(self)`
- funkcja `audit(address, method, path, status, detail)`
- funkcja `awaiting_login(screen)`
- funkcja `build_routes()`
- funkcja `clamp_enter_delay(value, default)`
- funkcja `find_login_url(screen, max_lines)`
- funkcja `join_wrapped_lines(lines)`
- funkcja `join_wrapped_text(text)`
- funkcja `load_or_create_token(path)`
- funkcja `log_path()`
- funkcja `normalize_ws(text)`
- funkcja `options(raw)`
- funkcja `prompt_holds(screen, text, probe)`
- funkcja `prompt_ready(screen)`
- funkcja `regenerate_token(path)`
- funkcja `start_if_enabled(app, raw_options)`
- funkcja `tail_lines(text, lines)`
- funkcja `token_path(opts)`

### `bterminal/remote_routes.py`
- funkcja `r_agent_restart(h, login)`
- funkcja `r_agent_work(h, login)`
- funkcja `r_group_open(h, group)`
- funkcja `r_group_show(h, group)`
- funkcja `r_group_tabs(h, group)`
- funkcja `r_groups(h)`
- funkcja `r_login_url(h, idx)`
- funkcja `r_session_open(h, name)`
- funkcja `r_sessions(h)`
- funkcja `r_tab_close(h, idx)`
- funkcja `r_tab_close_by_id(h, tab_id)`
- funkcja `r_tab_input(h, idx)`
- funkcja `r_tab_restart(h, idx)`
- funkcja `r_tab_text(h, idx)`
- funkcja `r_tab_text_by_id(h, tab_id)`
- funkcja `r_tab_title_by_id(h, tab_id)`
- funkcja `r_tabs(h)`

### `bterminal/sidecar_runtime.py`
- klasa `SidecarManifest`
  - `from_dict(cls, data)`
- klasa `SidecarDiscovery`
  - `load_all(self)`
- klasa `SidecarRunner`
  - `is_running(self, name)`
  - `start(self, name, manifest)`
  - `stop(self, name)`
  - `stop_all(self)`
- klasa `HealthChecker`
  - `ping(url, timeout)`

### `bterminal/sudo_askpass.py`
- klasa `SudoAskpassCache`
  - `clear(self)`
  - `ensure(self, password)`
  - `get_path(self)`
  - `is_set(self)`

### `bterminal/tab_groups.py`
- klasa `OpenRequest` (NamedTuple)
- funkcja `child_env(extra, environ)`
- funkcja `clean_title(value)`
- funkcja `exit_code(status)`
- funkcja `group_name_error(name)`
- funkcja `is_default_group(name)`
- funkcja `parse_open_request(body, environ, which)`

### `bterminal/tasks_db.py`
- funkcja `backfill_positions(db)`
- funkcja `migrate_add_position(db)`
- funkcja `task_sort_key(task_id)`

### `bterminal/ui/comms_bar.py`
- klasa `CommsBar` (Gtk.EventBox)
  - `destroy(self)`
  - `update(self, notifier)`
- funkcja `attach_comms_bar(tab)`

### `bterminal/ui/comms_view.py`
- klasa `CommsView` (Gtk.Box)
  - `apply_font(self)`
  - `bubble_margin(self)`
  - `focus_login(self, login)`
  - `get_label(self)`
  - `refresh(self)`
  - `stop(self)`
  - `unread_total(self)`
- funkcja `avatars_sender_color(login)`
- funkcja `bubble_side_margin(thread_width_px, ratio, min_px)`
- funkcja `bubble_width_px(thread_width_px, ratio, min_px)`

### `bterminal/ui/dialogs/ai_session.py`
- klasa `AISessionDialog` (ClaudeCodeDialog)
  - `get_active_provider_name(self)`
  - `get_data(self)`
- funkcja `is_valid_allowed_tool_rule(rule)`
- funkcja `parse_allowed_tools_text(text)`

### `bterminal/ui/dialogs/claude_code.py`
- klasa `ClaudeCodeDialog` (Gtk.Dialog)
  - `get_content_area(self)`
  - `get_data(self)`
  - `preset_docker(self, enabled)`
  - `validate(self)`

### `bterminal/ui/dialogs/options.py`
- klasa `OptionsDialog` (Gtk.Dialog)
  - `run_and_apply(self)`

### `bterminal/ui/dialogs/pricing_editor.py`
- klasa `PricingEditor` (Gtk.Box)
  - `add_model(self, key)`
  - `is_dirty(self)`
  - `overrides(self)`
  - `restore_all(self)`
  - `restore_selected(self)`
  - `save(self)`
  - `set_rate(self, key, rate, value)`
  - `table(self)`
- funkcja `parse_price(text)`

### `bterminal/ui/dialogs/sessions.py`
- klasa `SessionDialog` (Gtk.Dialog)
  - `get_data(self)`
  - `validate(self)`
- klasa `MacroStepRow` (Gtk.ListBoxRow)
  - `get_step(self)`
- klasa `MacroDialog` (Gtk.Dialog)
  - `get_data(self)`
  - `validate(self)`

### `bterminal/ui/dialogs/sudo_password.py`
- klasa `SudoPasswordDialog` (Gtk.Dialog)
  - `run_and_validate(self, cache)`

### `bterminal/ui/dialogs/usage_window.py`
- klasa `LimitsChart` (_Chart)
  - `downsample(cls, pts, since, until)`
  - `draw_chart(self, cr, w, h)`
  - `set_data(self, since, until, limits)`
- klasa `TokensChart` (_Chart)
  - `draw_chart(self, cr, w, h)`
  - `set_data(self, since, until, series, bucket)`
- klasa `UsageWindow` (Gtk.Window)
  - `refresh(self, reindex)`
- funkcja `agent_label(agent_type, is_sub)`
- funkcja `fmt_int(n)`
- funkcja `provider_color(provider)`

### `bterminal/ui/installer_wizard.py`
- klasa `InstallerWizard` (Gtk.Dialog)
  - `run_and_install(self)`
- funkcja `build_install_argv(repo_dir, selected_deps, no_sudo, action, purge)`
- funkcja `detect_install_state(home, repo_dir)`
- funkcja `parse_status_json_line(line)`
- funkcja `strip_ansi(text)`

### `bterminal/ui/panels/comms.py`
- klasa `CommsPanel` (Gtk.Box)
  - `refresh(self)`
  - `set_active_tab(self, tab)`
  - `start_overview_refresh(self)`
  - `start_tokens_refresh(self)`
  - `stop(self)`
  - `stop_overview_refresh(self)`
  - `stop_tokens_refresh(self)`

### `bterminal/ui/panels/consult.py`
- klasa `ConsultPanel` (Gtk.Box)
  - `refresh(self)`

### `bterminal/ui/panels/ctx_manager.py`
- klasa `CtxManagerPanel` (Gtk.Box)
  - `refresh(self)`
  - `set_active_tab(self, tab)`

### `bterminal/ui/panels/files.py`
- klasa `FilesPanel` (Gtk.Box)
  - `set_active_tab(self, tab)`

### `bterminal/ui/panels/git.py`
- klasa `GitPanel` (Gtk.Box)
  - `destroy(self)`
  - `refresh(self)`
  - `set_project_dir(self, path)`

### `bterminal/ui/panels/memory.py`
- klasa `MemoryPanel` (Gtk.Box)
  - `refresh(self)`
  - `set_active_tab(self, tab)`

### `bterminal/ui/panels/plugin_manager.py`
- klasa `PluginManagerPanel` (Gtk.Box)
  - `refresh(self)`
  - `set_active_tab(self, tab)`

### `bterminal/ui/panels/skills.py`
- klasa `SkillsPanel` (Gtk.Box)
  - `set_active_tab(self, tab)`

### `bterminal/ui/panels/tasks.py`
- klasa `TaskListPanel` (Gtk.Box)
  - `refresh(self)`
  - `set_active_tab(self, tab)`

### `bterminal/ui/sidebar.py`
- klasa `SessionSidebar` (Gtk.Box)
  - `last_session_config(self)`
  - `refresh(self)`
  - `run_claude_session(self, claude_id, run_mode)`
- funkcja `build_run_as_menu_items(session, registry)`
- funkcja `docker_menu_state(session)`
- funkcja `resolve_last_session_id(in_process_id, options)`
- funkcja `session_supports_resume_menu(session, registry)`

### `bterminal/ui/stats/__init__.py`
- funkcja `create_stats_reader_for_ai_config(ai_config, registry)`
- funkcja `stats_widget_options_for_ai_config(ai_config, registry)`

### `bterminal/ui/stats/base.py`
- klasa `TokenStats`
- klasa `PlanUsage`
- klasa `AbstractStatsReader` (ABC)
  - `cost_label(self, stats)`
  - `cost_note(self)`
  - `read_plan_usage(self)`
  - `read_session_cost(self, stats)`
  - `read_session_tokens(self)`
  - `set_process_getter(self, getter)`
- funkcja `format_usd(usd)`

### `bterminal/ui/stats/claude.py`
- klasa `ClaudeStatsReader` (AbstractStatsReader)
  - `cost_note(self)`
  - `read_plan_usage(self)`
  - `read_session_cost(self, stats)`
  - `read_session_tokens(self)`

### `bterminal/ui/stats/codex.py`
- klasa `CodexStatsReader` (AbstractStatsReader)
  - `cost_label(self, stats)`
  - `cost_note(self)`
  - `read_plan_usage(self)`
  - `read_session_cost(self, stats)`
  - `read_session_tokens(self)`
- funkcja `parse_codex_log(path)`

### `bterminal/ui/stats/copilot.py`
- klasa `CopilotStatsReader` (AbstractStatsReader)
  - `cost_label(self, stats)`
  - `read_session_cost(self, stats)`
  - `read_session_tokens(self)`
- funkcja `parse_copilot_session(events_path)`
- funkcja `session_cwd(events_path)`

### `bterminal/ui/stats/widget.py`
- klasa `SessionStatsBar` (Gtk.Box)
  - `increment_prompt(self)`
  - `stop(self)`

### `bterminal/ui/tab_groups.py`
- klasa `TabGroups`
  - `close_group(self, group)`
  - `current_page(self)`
  - `cycle(self, step, wrap)`
  - `find(self, tab_id)`
  - `has_activity(self, group)`
  - `is_shown(self, page)`
  - `keeps_finished(self, page)`
  - `mark_finished(self, page)`
  - `open_tab(self, group, request, tab_id)`
  - `pages(self, group)`
  - `present(self, page)`
  - `set_title(self, page, title)`
  - `show(self, group, focus)`
  - `summary(self)`
  - `visible_pages(self)`
- funkcja `group_of(page)`
- funkcja `tab_id_of(page)`

### `bterminal/ui/terminal_tab.py`
- klasa `TerminalTab` (Gtk.Box)
  - `claude_config(self)`
  - `claude_config(self, value)`
  - `comms_hold_reason(self)`
  - `copy_login_url(self)`
  - `copy_selection(self)`
  - `flush_comms_notification(self)`
  - `get_label(self)`
  - `is_child_alive(self)`
  - `queue_comms_notification(self, text, on_injected, force, bypass_guard)`
  - `queue_intro_prompt(self, text)`
  - `run_macro(self, macro)`
  - `screen_login_url(self)`
  - `spawn_ai_cli(self, config)`
  - `spawn_command(self, argv, cwd, envv, size)`
  - `spawn_local_shell(self)`
  - `spawn_ssh(self, host, port, username, key_file)`
- funkcja `build_intro_inject_payload(intro_prompt)`
- funkcja `cli_ready_for_intro(screen_text)`
- funkcja `compute_tab_label(ai_config, session_name, count, registry, kind)`
- funkcja `extract_rules_inject_bytes(provider_name, project_name, rules_stdout)`
- funkcja `intro_delivery_probe(intro_prompt)`
- funkcja `intro_prompt_fits_argv(intro_prompt)`
- funkcja `intro_was_delivered(screen_text, intro_prompt)`
- funkcja `should_inject_rules(ai_config, registry)`
- funkcja `should_run_auto_trigger(ai_config, registry)`

### `bterminal/ui/wheel_guard.py`
- funkcja `guard_scroll(root)`

### `bterminal/usage/claude_log.py`
- klasa `MessageRecord`
- klasa `Bucket`
  - `add(self, usage, cost)`
  - `fresh_tokens(self)`
  - `merged(self, other)`
- klasa `SessionSummary`
  - `total(self)`
- klasa `ClaudeSessionLog`
  - `iter_messages(self)`
  - `refresh(self)`
  - `summary(self, table)`
- funkcja `combine_summaries(summaries)`
- funkcja `parse_claude_session(main_path, table)`
- funkcja `subagent_dir(main_path)`

### `bterminal/usage/claude_registry.py`
- klasa `RegistryEntry`
- funkcja `default_sessions_dir()`
- funkcja `depth_below(pid, root, proc_root)`
- funkcja `find_session_for_process(root_pid, sessions_dir, proc_root)`
- funkcja `find_transcript(session_id, projects_dir, project_dirs)`
- funkcja `parent_pid(pid, proc_root)`
- funkcja `project_key(path)`

### `bterminal/usage/codex_log.py`
- funkcja `delta_usage(prev, cur)`
- funkcja `is_empty(usage)`
- funkcja `rate_limit_windows(payload)`
- funkcja `read_totals(payload)`
- funkcja `request_prompt_tokens(payload)`

### `bterminal/usage/index.py`
- klasa `UsageIndex`
  - `close(self)`
  - `update(self, progress, should_stop)`
- funkcja `connect(db_path)`
- funkcja `default_db_path(home)`
- funkcja `record_claude_plan(db_path, data, ts)`
- funkcja `record_limits(conn, provider, points, last)`
- funkcja `source_dirs(home)`

### `bterminal/usage/pricing.py`
- klasa `ResolvedRates`
- klasa `Usage`
  - `cache_write(self)`
  - `prompt_tokens(self)`
- funkcja `builtin_table()`
- funkcja `cache_write_mult(rates)`
- funkcja `effective_table()`
- funkcja `is_long_context(rates, usage)`
- funkcja `legacy_flat_table(table)`
- funkcja `load_overrides(path)`
- funkcja `long_context_threshold(rates)`
- funkcja `merge_overrides(table, overrides)`
- funkcja `message_cost(model, usage, table)`
- funkcja `normalize_model(model)`
- funkcja `overrides_from_table(table)`
- funkcja `overrides_path()`
- funkcja `provider_of(model)`
- funkcja `resolve(model, table)`
- funkcja `save_overrides(models, path)`
- funkcja `usage_cost(rates, usage, long_context)`
- funkcja `usage_from_api(raw)`

### `bterminal/usage/report.py`
- klasa `Totals`
  - `add(self, usage, cost, responses, hour, session_key, provider, run_key)`
  - `fresh_tokens(self)`
  - `tokens_per_hour(self)`
- klasa `Report`
- funkcja `build_report(since, until, provider, db_path, home, table)`
