"""Перенос одной Job (брони) из SQLite в PostgreSQL."""
import argparse
import sqlite3

from sqlalchemy import create_engine, text


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="src", required=True,
                    help="sqlite:///old.sqlite3")
    ap.add_argument("--to", dest="dst", required=True,
                    help="postgresql+psycopg://user:pass@host:5432/db")
    ap.add_argument("--job-id", required=True)
    args = ap.parse_args()

    src_path = args.src.replace("sqlite:///", "")
    src = sqlite3.connect(src_path)
    src.row_factory = sqlite3.Row
    dst = create_engine(args.dst)

    booking = src.execute(
        "SELECT * FROM bookings WHERE id = ?", (args.job_id,)
    ).fetchone()
    if not booking:
        raise SystemExit(f"booking {args.job_id} not found in {src_path}")
    history = src.execute(
        "SELECT * FROM booking_history WHERE booking_id = ? ORDER BY id",
        (args.job_id,),
    ).fetchall()
    notifs = src.execute(
        "SELECT * FROM notifications WHERE booking_id = ?", (args.job_id,)
    ).fetchall()

    with dst.begin() as conn:
        conn.execute(text("""
            INSERT INTO bookings (id, owner_id, room_id, topic, start_at,
                                  end_at, state, version, created_at,
                                  updated_at)
            VALUES (:id, :owner_id, :room_id, :topic, :start_at, :end_at,
                    :state, :version, :created_at, :updated_at)
            ON CONFLICT (id) DO NOTHING
        """), dict(booking))
        for h in history:
            conn.execute(text("""
                INSERT INTO booking_history (booking_id, from_state,
                                             to_state, reason, at,
                                             correlation_id)
                VALUES (:booking_id, :from_state, :to_state, :reason, :at,
                        :correlation_id)
            """), dict(h))
        for n in notifs:
            conn.execute(text("""
                INSERT INTO notifications (id, booking_id, kind, status,
                                           attempts, last_error, created_at)
                VALUES (:id, :booking_id, :kind, :status, :attempts,
                        :last_error, :created_at)
                ON CONFLICT (id) DO NOTHING
            """), dict(n))

    print(f"migrated booking {args.job_id}: "
          f"{len(history)} history rows, {len(notifs)} notifications")


if __name__ == "__main__":
    main()
