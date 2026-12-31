# OpenShift RPM

Keep the native spec and upstream build targets. Limit edits to the single
spec for this project. Preserve version macros, installed paths, release
numbering and other architectures. The same 4.22 fork serves EL9 and EL10.

For oc.spec the build job supplies goversioninfo via Go. Remove a redundant
goversioninfo RPM BuildRequires while retaining the Windows build.
For crio-credential-provider.spec provide the ose-crio-credential-provider
capability required by the OS while retaining the crio-credential-provider
package name. Add no workaround that upstream has already made unnecessary.
