import Darwin
import Foundation
import Virtualization

guard VZVirtualMachine.isSupported else { exit(2) }
VZMacOSRestoreImage.fetchLatestSupported { result in
  do {
    let image = try result.get()
    print(
      image.url.scheme ?? "-", image.url.host ?? "-", image.buildVersion, image.isSupported,
      image.mostFeaturefulSupportedConfiguration != nil)
    guard image.url.scheme == "https", let host = image.url.host,
      host == "updates.cdn-apple.com" || host.hasSuffix(".apple.com"),
      let req = image.mostFeaturefulSupportedConfiguration
    else {
      print("Unsupported")
      exit(3)
    }
    print(image.buildVersion, req.minimumSupportedCPUCount, req.minimumSupportedMemorySize)
    print(image.url.absoluteString)
    exit(0)
  } catch {
    print(error)
    exit(4)
  }
}
dispatchMain()
