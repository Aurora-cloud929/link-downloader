//go:build !windows && !darwin

package main

func lockDir(string) (func(), error) { return func() {}, nil }
