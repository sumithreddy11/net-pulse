"""Puts long statistics replies back together.

A switch splits a long reply into several messages. Incomplete, oversized or outdated replies are
dropped as a whole, so rates are never computed from half of the counters.
"""

import time


class StatsReplies:
    def _complete_stats_reply(self, msg, stats_type, pending_replies, expired_replies):
        """All entries of a reply once its last part has arrived, otherwise None."""
        datapath = msg.datapath
        switch_id = datapath.id
        datapaths = getattr(self, "datapaths", None)
        if datapaths is not None and datapaths.get(switch_id) is not datapath:
            return None

        xid = getattr(msg, "xid", None)
        flags = getattr(msg, "flags", None)

        if xid is None or not isinstance(flags, int):
            print(
                f"[{stats_type} STATS] Discarding malformed reply from s{switch_id}: "
                f"xid={xid!r}, flags={flags!r}"
            )
            return

        now_monotonic = time.monotonic()
        timeout_seconds = 30.0
        max_pending_replies = 128
        max_expired_replies = 4096
        max_entries_per_reply = 65536

        def remember_discarded_reply(key, reply_datapath):
            # Keep a bounded quarantine for incomplete/discarded XIDs.
            expired_replies[key] = {
                "datapath": reply_datapath,
                "expires": now_monotonic + timeout_seconds,
            }

            if len(expired_replies) > max_expired_replies:
                oldest_key = min(expired_replies, key=lambda item: expired_replies[item]["expires"])
                expired_replies.pop(oldest_key, None)

        # Expire incomplete responses without processing their partial data.
        for pending_key, pending in list(pending_replies.items()):
            if now_monotonic - pending["created"] > timeout_seconds:
                pending_replies.pop(pending_key, None)
                remember_discarded_reply(pending_key, pending["datapath"])
                print(
                    f"[{stats_type} STATS] Expired incomplete multipart reply "
                    f"s{pending_key[0]} xid={pending_key[2]}"
                )

        for expired_key, tombstone in list(expired_replies.items()):
            if now_monotonic > tombstone["expires"]:
                expired_replies.pop(expired_key, None)

        more_flag = getattr(datapath.ofproto, "OFPMPF_REPLY_MORE", 1)
        has_more = bool(flags & more_flag)
        reply_key = (switch_id, id(datapath), xid)

        # A quarantined XID is discarded until its quarantine expires.
        tombstone = expired_replies.get(reply_key)
        if tombstone is not None:
            if tombstone["datapath"] is datapath:
                if not has_more:
                    expired_replies.pop(reply_key, None)
                print(
                    f"[{stats_type} STATS] Discarding quarantined fragment "
                    f"s{switch_id} xid={xid}"
                )
                return
            expired_replies.pop(reply_key, None)

        if has_more:
            pending = pending_replies.get(reply_key)

            if pending is not None and pending["datapath"] is not datapath:
                # Never combine fragments across datapath connections.
                pending_replies.pop(reply_key, None)
                remember_discarded_reply(reply_key, pending["datapath"])
                pending = None

            if pending is None:
                if len(pending_replies) >= max_pending_replies:
                    remember_discarded_reply(reply_key, datapath)
                    print(
                        f"[{stats_type} STATS] Pending-reply limit reached; "
                        f"quarantining multipart reply s{switch_id} xid={xid}"
                    )
                    return

                pending = {
                    "datapath": datapath,
                    "created": now_monotonic,
                    "body": [],
                }
                pending_replies[reply_key] = pending

            fragment_body = list(msg.body)
            if len(pending["body"]) + len(fragment_body) > max_entries_per_reply:
                pending_replies.pop(reply_key, None)
                remember_discarded_reply(reply_key, datapath)
                print(
                    f"[{stats_type} STATS] Discarding oversized multipart reply "
                    f"s{switch_id} xid={xid}"
                )
                return

            pending["body"].extend(fragment_body)
            return

        # This is the final fragment, or a normal single-fragment reply.
        pending = pending_replies.get(reply_key)

        if pending is not None:
            if pending["datapath"] is not datapath:
                pending_replies.pop(reply_key, None)
                remember_discarded_reply(reply_key, pending["datapath"])
                remember_discarded_reply(reply_key, datapath)
                print(
                    f"[{stats_type} STATS] Discarding mismatched datapath "
                    f"s{switch_id} xid={xid}"
                )
                return

            pending_replies.pop(reply_key, None)
            completed_stats = pending["body"] + list(msg.body)
        else:
            completed_stats = list(msg.body)

        if len(completed_stats) > max_entries_per_reply:
            remember_discarded_reply(reply_key, datapath)
            print(
                f"[{stats_type} STATS] Discarding oversized statistics reply "
                f"s{switch_id} xid={xid}"
            )
            return

        return completed_stats

    def _clear_stats_session(self, datapath):
        """Forget the counters of a switch that disconnected; they restart at zero."""
        switch_id = datapath.id
        for attribute in (
            "_pending_port_stats_replies",
            "_expired_port_stats_replies",
            "_pending_flow_stats_replies",
            "_expired_flow_stats_replies",
        ):
            replies = getattr(self, attribute, {})
            for key, reply in list(replies.items()):
                if key[0] == switch_id and reply["datapath"] is datapath:
                    replies.pop(key)
        for attribute, dpid_index in (
            ("previous_port_stats", 0),
            ("previous_flow_sensor_stats", 1),
        ):
            counters = getattr(self, attribute, {})
            for key in list(counters):
                if key[dpid_index] == switch_id:
                    counters.pop(key)
