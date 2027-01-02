# Runtime modules staged into rendered branches.

mod check-kernel 'scripts/runtime/check-kernel.just'
mod image 'scripts/runtime/image.just'
mod install 'scripts/runtime/install.just'
mod kola 'scripts/runtime/kola.just'
mod promote 'scripts/runtime/promote.just'
mod provider 'scripts/runtime/provider.just'
mod sig 'scripts/runtime/sig.just'

# Host-side modules; optional so rendered branches only stage runtime modules.

mod? dispatch 'scripts/dispatch.just'
mod? kernel 'scripts/kernel.just'
mod? render 'scripts/render.just'
mod? scos-base 'scripts/scos-base.just'
mod? stage 'scripts/stage.just'
