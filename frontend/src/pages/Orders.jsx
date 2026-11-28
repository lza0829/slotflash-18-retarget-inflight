import React, { useEffect, useState } from "react";
import { api } from "../api";

function Retarget({ row, fws, onResult }) {
  const [slot, setSlot] = useState(row.target_slot);
  const [fw, setFw] = useState(row.firmware_id);
  // 改目标由后端按全局跟随臂一笔裁决，前端不抛会话提问
  const submit = () =>
    api.changeTarget(row.id, { target_slot: slot, firmware_id: fw }).then((r) => onResult(r));
  return (
    <span className="row">
      <select value={slot} onChange={(e) => setSlot(e.target.value)}>
        <option value="A">槽 A</option>
        <option value="B">槽 B</option>
      </select>
      <select value={fw} onChange={(e) => setFw(Number(e.target.value))}>
        {fws.map((f) => (
          <option key={f.id} value={f.id}>
            {f.version}
          </option>
        ))}
      </select>
      <button className="btn" onClick={submit}>
        改目标
      </button>
    </span>
  );
}

export default function Orders() {
  const [rows, setRows] = useState([]);
  const [boards, setBoards] = useState([]);
  const [fws, setFws] = useState([]);
  const [boardId, setBoardId] = useState(1);
  const [slot, setSlot] = useState("B");
  const [fwId, setFwId] = useState(1);
  const [verdict, setVerdict] = useState(null);

  const load = () => {
    api.orders().then(setRows);
    api.boards().then((b) => {
      setBoards(b);
      if (b[0]) setBoardId(b[0].id);
    });
    api.firmwares().then((f) => {
      setFws(f);
      if (f[0]) setFwId(f[0].id);
    });
  };
  useEffect(() => {
    load();
  }, []);

  const onRetarget = (r) => {
    const d = r.detail || r; // 409 时后端把裁决放在 detail
    if (d && d.结果) {
      setVerdict(
        `单#${d.单?.id ?? "?"} 改目标 → ${d.结果}（${d.臂}，流水#${d.流水号}${d.原因 ? `，${d.原因}` : ""}）`
      );
    } else {
      setVerdict(`改目标失败：${(r && r.detail) || "未知"}`);
    }
    load();
  };

  return (
    <div className="stack">
      <section className="panel">
        <h1>写闪单</h1>
        <p className="muted">指定板卡、目标槽与固件包，开一张写闪事务。开写瞬间目标快照进单，即单内锁定目标戳。</p>
        <div className="row">
          <select value={boardId} onChange={(e) => setBoardId(Number(e.target.value))}>
            {boards.map((b) => (
              <option key={b.id} value={b.id}>
                {b.name}
              </option>
            ))}
          </select>
          <select value={slot} onChange={(e) => setSlot(e.target.value)}>
            <option value="A">槽 A</option>
            <option value="B">槽 B</option>
          </select>
          <select value={fwId} onChange={(e) => setFwId(Number(e.target.value))}>
            {fws.map((f) => (
              <option key={f.id} value={f.id}>
                {f.version}
              </option>
            ))}
          </select>
          <button
            className="btn"
            onClick={() =>
              api.createOrder({ board_id: boardId, target_slot: slot, firmware_id: fwId }).then(load)
            }
          >
            开写闪
          </button>
        </div>
        {verdict && <p className="mono">{verdict}</p>}
      </section>
      <section className="panel">
        <h2>单据</h2>
        <table className="table">
          <thead>
            <tr>
              <th>ID</th>
              <th>板卡</th>
              <th>锁定目标戳</th>
              <th>生效目标</th>
              <th>跟随</th>
              <th>状态</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.id}>
                <td>{r.id}</td>
                <td>{r.board_name}</td>
                <td className="mono">
                  {r.locked_slot}·{r.locked_firmware_version || `fw${r.locked_firmware_id}`}
                </td>
                <td className="mono">
                  {r.target_slot}·{r.firmware_version}
                </td>
                <td>{r.follow_seq > 0 ? `已跟随×${r.follow_seq}` : "—"}</td>
                <td>{r.status}</td>
                <td>
                  {r.status === "写闪中" && (
                    <span className="row">
                      <Retarget key={`${r.id}-${r.target_slot}-${r.firmware_id}`} row={r} fws={fws} onResult={onRetarget} />
                      <button className="btn" onClick={() => api.closeOrder(r.id).then(load)}>
                        收口
                      </button>
                    </span>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </div>
  );
}
