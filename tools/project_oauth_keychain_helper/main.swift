import Darwin
import Foundation
import Security

private let maximumItemBytes = 72 * 1024
private let claudeService = "org.agent-memory-lab.oauth.claude-code.v1"
private let claudeAccount = "agent-memory-lab/claude-code/refresh-token"
private let codexService = "org.agent-memory-lab.oauth.codex.v1"
private let codexAccount = "agent-memory-lab/codex/auth-json"

private enum HelperExit {
    static let invalidRequest: Int32 = 64
    static let backendFailure: Int32 = 70
    static let itemNotFound: Int32 = 44
    static let itemAlreadyExists: Int32 = 45
}

private enum Operation: String {
    case read
    case create
    case replace
}

private func finish(_ code: Int32) -> Never {
    Darwin.exit(code)
}

private func isExactProjectItem(service: String, account: String) -> Bool {
    return (service == claudeService && account == claudeAccount)
        || (service == codexService && account == codexAccount)
}

private func readBoundedInput(required: Bool) -> Data {
    var value = Data()
    do {
        while true {
            let remaining = maximumItemBytes + 1 - value.count
            if remaining <= 0 {
                finish(HelperExit.invalidRequest)
            }
            let chunk = try FileHandle.standardInput.read(
                upToCount: min(8 * 1024, remaining)
            ) ?? Data()
            if chunk.isEmpty {
                break
            }
            value.append(chunk)
            if value.count > maximumItemBytes {
                finish(HelperExit.invalidRequest)
            }
        }
    } catch {
        finish(HelperExit.backendFailure)
    }
    if required {
        if value.isEmpty {
            finish(HelperExit.invalidRequest)
        }
    } else if !value.isEmpty {
        finish(HelperExit.invalidRequest)
    }
    return value
}

private func itemQuery(service: String, account: String) -> [CFString: Any] {
    return [
        kSecClass: kSecClassGenericPassword,
        kSecAttrService: service,
        kSecAttrAccount: account,
        kSecUseAuthenticationUI: kSecUseAuthenticationUIFail,
    ]
}

private func readItem(service: String, account: String) -> Never {
    _ = readBoundedInput(required: false)
    var query = itemQuery(service: service, account: account)
    query[kSecReturnData] = true
    query[kSecMatchLimit] = kSecMatchLimitOne
    var item: CFTypeRef?
    let status = SecItemCopyMatching(query as CFDictionary, &item)
    if status == errSecItemNotFound {
        finish(HelperExit.itemNotFound)
    }
    guard status == errSecSuccess, let data = item as? Data,
          !data.isEmpty, data.count <= maximumItemBytes
    else {
        finish(HelperExit.backendFailure)
    }
    FileHandle.standardOutput.write(data)
    finish(EXIT_SUCCESS)
}

private func createItem(service: String, account: String) -> Never {
    let value = readBoundedInput(required: true)
    var attributes = itemQuery(service: service, account: account)
    attributes[kSecValueData] = value
    attributes[kSecAttrAccessible] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
    attributes[kSecAttrLabel] = "Agent Memory Lab OAuth"
    let status = SecItemAdd(attributes as CFDictionary, nil)
    if status == errSecDuplicateItem {
        finish(HelperExit.itemAlreadyExists)
    }
    finish(status == errSecSuccess ? EXIT_SUCCESS : HelperExit.backendFailure)
}

private func replaceItem(service: String, account: String) -> Never {
    let value = readBoundedInput(required: true)
    let query = itemQuery(service: service, account: account)
    let replacement: [CFString: Any] = [kSecValueData: value]
    let status = SecItemUpdate(query as CFDictionary, replacement as CFDictionary)
    if status == errSecItemNotFound {
        finish(HelperExit.itemNotFound)
    }
    finish(status == errSecSuccess ? EXIT_SUCCESS : HelperExit.backendFailure)
}

guard CommandLine.arguments.count == 4,
      let operation = Operation(rawValue: CommandLine.arguments[1])
else {
    finish(HelperExit.invalidRequest)
}
let service = CommandLine.arguments[2]
let account = CommandLine.arguments[3]
guard isExactProjectItem(service: service, account: account) else {
    finish(HelperExit.invalidRequest)
}

switch operation {
case .read:
    readItem(service: service, account: account)
case .create:
    createItem(service: service, account: account)
case .replace:
    replaceItem(service: service, account: account)
}
