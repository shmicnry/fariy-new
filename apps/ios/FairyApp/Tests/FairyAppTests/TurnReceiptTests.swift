import Foundation
import XCTest
@testable import FairyApp

final class TurnReceiptTests: XCTestCase {
    func testReceiptKeepsUnderstandingAndExecutionSeparateFromReplyAndMemory() throws {
        let data = Data("""
        {
          "turn_id": "t1",
          "input": {"status": "received"},
          "processing": {"status": "processed", "understanding_verified": false},
          "memory": {"status": "mixed", "counts": {"pending_review": 1, "confirmed": 2, "rejected": 0, "unavailable": 1}},
          "execution": {"status": "no_receipt"}
        }
        """.utf8)
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        let value = try decoder.decode(TurnReceipt.self, from: data)
        XCTAssertEqual(value.turnId, "t1")
        XCTAssertEqual(value.processing.summary, "已处理 · 理解未核实")
        XCTAssertEqual(value.memory.summary, "待审阅 1 · 已确认 2 · 记录不可用 1")
        XCTAssertEqual(value.execution.status, "no_receipt")
    }
}
