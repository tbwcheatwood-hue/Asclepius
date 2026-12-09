shader_type spatial;
render_mode blend_add, cull_front, depth_draw_never, unshaded, shadows_disabled;

// Atmospheric shell on the inside of a slightly larger sphere.
//
// Two terms stand in for scattering, without claiming to be a physical model:
// a Rayleigh-like blue that is strongest at the limb and on the sun side, and a
// warm Mie-like band that appears where the surface turns from day to night.
// Both follow the sun vector the app sets.

uniform vec3 atmosphere_color : source_color = vec3(0.30, 0.55, 0.95);
uniform vec3 sunset_color : source_color = vec3(1.0, 0.55, 0.28);
uniform vec3 sun_dir = vec3(0.28, 0.34, -0.90);
uniform float intensity : hint_range(0.0, 3.0) = 1.0;
uniform float falloff : hint_range(1.0, 8.0) = 3.4;
uniform float rayleigh : hint_range(0.0, 2.0) = 1.0;
uniform float mie : hint_range(0.0, 2.0) = 0.6;
uniform float mie_width : hint_range(0.01, 0.6) = 0.18;

varying vec3 v_world_normal;
varying vec3 v_world_pos;

void vertex() {
	v_world_normal = normalize((MODEL_MATRIX * vec4(NORMAL, 0.0)).xyz);
	v_world_pos = (MODEL_MATRIX * vec4(VERTEX, 1.0)).xyz;
}

void fragment() {
	vec3 view_dir = normalize(CAMERA_POSITION_WORLD - v_world_pos);
	vec3 n = normalize(-v_world_normal);
	float rim = pow(1.0 - clamp(dot(n, view_dir), 0.0, 1.0), falloff);

	float sun_dot = dot(n, normalize(sun_dir));
	float sun_side = smoothstep(-0.45, 0.5, sun_dot);

	// Forward scattering at the terminator: a warm band right where the lit
	// side meets the dark side.
	float twilight = exp(-pow((sun_dot - 0.05) / mie_width, 2.0));

	vec3 colour = atmosphere_color * rayleigh * (0.15 + 0.85 * sun_side);
	colour += sunset_color * mie * twilight;
	ALBEDO = colour * rim * intensity;
	ALPHA = clamp(rim * intensity, 0.0, 1.0);
}
