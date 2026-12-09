shader_type spatial;
render_mode blend_add, cull_front, depth_draw_never, unshaded, shadows_disabled;

// Atmospheric shell: drawn on the inside of a slightly larger sphere, so the
// glow is strongest at the limb and fades to nothing over the disc.

uniform vec3 atmosphere_color : source_color = vec3(0.30, 0.55, 0.95);
uniform vec3 sun_dir = vec3(0.28, 0.34, -0.90);
uniform float intensity : hint_range(0.0, 3.0) = 1.0;
uniform float falloff : hint_range(1.0, 8.0) = 3.4;

varying vec3 v_world_normal;
varying vec3 v_world_pos;

void vertex() {
	v_world_normal = normalize((MODEL_MATRIX * vec4(NORMAL, 0.0)).xyz);
	v_world_pos = (MODEL_MATRIX * vec4(VERTEX, 1.0)).xyz;
}

void fragment() {
	vec3 view_dir = normalize(CAMERA_POSITION_WORLD - v_world_pos);
	float rim = pow(1.0 - clamp(dot(normalize(-v_world_normal), view_dir), 0.0, 1.0), falloff);
	float sun_side = smoothstep(-0.45, 0.5, dot(normalize(-v_world_normal), normalize(sun_dir)));
	ALBEDO = atmosphere_color * rim * intensity * (0.15 + 0.85 * sun_side);
	ALPHA = clamp(rim * intensity, 0.0, 1.0);
}
